"""Money X-Ray: reads a business's real customer chats and shows how many customers (and how much money)
it lost because nobody answered, or answered too late. Then one button builds the agent that fixes it.

Where the chats come from (all optional, combined):
- the business's own Telegram bot (table tg_drafts: customer message + the owner's Send/Skip tap),
- chat exports the owner drops into businesses/<slug>/xray/:
    * Telegram Desktop: Settings > Advanced > Export Telegram data > JSON (result.json),
    * Instagram: Accounts Center > Download your information > Messages > JSON (message_1.json files),
- the inbox folder (businesses/<slug>/inbox/*.txt waiting, inbox/done/ answered).

No model call is needed: everything is counted in code, so it is free, fast and the same every time.
The money figure is an ESTIMATE and the report shows exactly how it was calculated.

Settings (optional) in businesses/<slug>/business.yaml:

    xray:
      average_order: 150000     # average sale, in your currency
      currency: so'm
      conversion: 0.25          # share of interested customers who usually buy (0-1)
      work_hours: "09-21"       # when someone answers today
      utc_offset: 5             # your time zone (Tashkent 5, Istanbul 3)
      slow_minutes: 60          # a reply later than this counts as slow
      owner_names: ["Lumico"]   # how you appear in exports (found automatically when empty)
"""
from __future__ import annotations

import json
import re
import sqlite3
import statistics
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import yaml

from . import db
from .config import BUSINESSES_DIR
from .safe_io import write_text_atomic

DEFAULTS = {"average_order": 0, "currency": "USD", "conversion": 0.25, "work_hours": "09-21", "utc_offset": 5,
            "slow_minutes": 60, "owner_names": [], "days": 30}
SLOW_LOSS = 0.5          # share of customers lost when the reply comes late (estimate, shown in the report)
NEW_CONVERSATION = timedelta(hours=12)   # a customer writing again after this long starts a new inquiry

# Words customers use when they want to buy (en, ru, uz, kaa/kk, tr). Matched at word starts.
INTENT = ["price", "cost", "how much", "order", "buy", "available", "deliver", "book", "address", "discount",
          "цен", "сколько", "стоим", "заказ", "купить", "есть ли", "доставк", "адрес", "скидк", "запис",
          "narx", "narq", "qancha", "qansha", "нарх", "канча", "қанша", "buyurtma", "zakaz", "заказ", "sotib",
          "bormi", "bor ma", "бор ми", "манзил", "manzil", "dostavka", "yetkaz", "chegirma", "bahas", "баҳа", "баға",
          "fiyat", "kaç", "ne kadar", "sipariş", "satın", "adres", "indirim", "randevu"]
PRICE_WORDS = ["price", "cost", "how much", "цен", "сколько", "стоим", "narx", "narq", "qancha", "qansha", "нарх",
               "канча", "қанша", "bahas", "баҳа", "баға", "fiyat", "kaç", "ne kadar"]


@dataclass
class Msg:
    thread: str
    ts: datetime                 # UTC
    owner: bool                  # True = the business wrote it
    text: str
    source: str
    known_reply: bool | None = None   # inbox files: we only know whether it was answered, not when


@dataclass
class Inquiry:
    thread: str
    ts: datetime
    text: str
    source: str
    lead: bool
    price_question: bool
    after_hours: bool
    delay_min: float | None      # None = never answered
    answered: bool


@dataclass
class Report:
    business: str
    settings: dict[str, Any]
    period_from: str = ""
    period_to: str = ""
    sources: dict[str, int] = field(default_factory=dict)
    inquiries: int = 0
    leads: int = 0
    unanswered_leads: int = 0
    slow_leads: int = 0
    after_hours_leads: int = 0
    after_hours_unanswered: int = 0
    price_questions: int = 0
    median_delay_min: float | None = None
    lost_customers: float = 0.0
    lost_money: float = 0.0
    findings: list[dict[str, Any]] = field(default_factory=list)
    examples: list[dict[str, str]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


# ---------------------------------------------------------------- settings

def settings(slug: str, base_dir: Path | None = None) -> dict[str, Any]:
    path = (base_dir or BUSINESSES_DIR) / slug / "business.yaml"
    raw = {}
    if path.is_file():
        raw = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("xray") or {}
    out = dict(DEFAULTS)
    out.update({k: v for k, v in raw.items() if k in DEFAULTS and v is not None})
    try:
        start, end = (int(x) for x in str(out["work_hours"]).replace(":00", "").split("-"))
    except ValueError:
        start, end = 9, 21
    out["_hours"] = (start, end)
    out["conversion"] = min(max(float(out["conversion"]), 0.0), 1.0)
    out["average_order"] = max(float(out["average_order"] or 0), 0.0)
    out["owner_names"] = [str(n).strip().lower() for n in out["owner_names"] or [] if str(n).strip()]
    return out


# ---------------------------------------------------------------- reading chats

def _utc(text: str) -> datetime:
    dt = datetime.fromisoformat(text)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def from_telegram_bot(conn: sqlite3.Connection, business_id: int) -> list[Msg]:
    out = []
    for r in conn.execute("SELECT * FROM tg_drafts WHERE business_id = ? ORDER BY id", (business_id,)):
        thread = f"tg-bot:{r['customer_chat_id']}"
        out.append(Msg(thread, _utc(r["created_at"]), False, r["text"], "telegram_bot"))
        if r["status"] == "sent" and r["decided_at"]:
            out.append(Msg(thread, _utc(r["decided_at"]), True, r["reply"], "telegram_bot"))
    return out


def _tg_text(m: dict[str, Any]) -> str:
    t = m.get("text", "")
    if isinstance(t, list):  # Telegram splits formatted text into parts
        t = "".join(p if isinstance(p, str) else str(p.get("text", "")) for p in t)
    return str(t)


def _parse_export(data: Any, name: str) -> list[tuple[str, list[tuple[datetime, str, str]]]]:
    """Return [(thread, [(ts, sender, text), ...])] from a Telegram or Instagram JSON export."""
    threads = []
    if isinstance(data, dict) and "participants" in data and "messages" in data:          # Instagram
        title = data.get("title") or name
        msgs = [(datetime.fromtimestamp(m["timestamp_ms"] / 1000, timezone.utc), str(m.get("sender_name", "")),
                 str(m.get("content", ""))) for m in data["messages"] if "timestamp_ms" in m]
        threads.append((f"instagram:{title}", msgs))
        return threads
    chats = []
    if isinstance(data, dict) and isinstance(data.get("chats"), dict):                      # Telegram, all chats
        chats = data["chats"].get("list", [])
    elif isinstance(data, dict) and "messages" in data:                                    # Telegram, one chat
        chats = [data]
    for c in chats:
        if c.get("type") not in (None, "personal_chat", "bot_chat", "private_supergroup") and c.get("type"):
            continue
        msgs = []
        for m in c.get("messages", []):
            if m.get("type", "message") != "message":
                continue
            if m.get("date_unixtime"):
                ts = datetime.fromtimestamp(int(m["date_unixtime"]), timezone.utc)
            elif m.get("date"):
                ts = _utc(m["date"])
            else:
                continue
            msgs.append((ts, str(m.get("from") or m.get("from_id") or ""), _tg_text(m)))
        threads.append((f"telegram:{c.get('name') or c.get('id') or name}", msgs))
    return threads


def _guess_owners(threads: list[tuple[str, list[tuple[datetime, str, str]]]]) -> set[str]:
    """Find the business in an export. A chat is named after the customer, so in each chat the business
    is a sender other than the chat's name; across chats it is the one that shows up most often."""
    seen: Counter[str] = Counter()
    for thread, msgs in threads:
        title = thread.split(":", 1)[1].lower()
        senders = {s.lower() for _, s, _ in msgs if s}
        seen.update(senders - {title} if title in senders else senders if len(threads) > 1 else set())
    if not seen:
        return set()
    top, count = seen.most_common(1)[0]
    return {top} if count >= 1 and (len(threads) == 1 or count > 1 or len(seen) == 1) else set()


def from_exports(folder: Path, owner_names: list[str]) -> list[Msg]:
    if not folder.is_dir():
        return []
    threads = []
    for path in sorted(folder.rglob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        threads += _parse_export(data, path.stem)
    owners = set(owner_names) or _guess_owners(threads)
    out = []
    for thread, msgs in threads:
        for ts, sender, text in msgs:
            out.append(Msg(thread, ts, sender.lower() in owners, text, thread.split(":", 1)[0]))
    return out


def from_inbox(folder: Path) -> list[Msg]:
    out = []
    for sub, answered in ((folder, False), (folder / "done", True)):
        if not sub.is_dir():
            continue
        for p in sorted(sub.iterdir()):
            if p.is_file() and p.suffix.lower() in {".txt", ".eml", ".md"}:
                ts = datetime.fromtimestamp(p.stat().st_mtime, timezone.utc)
                text = p.read_text(encoding="utf-8-sig", errors="replace")[:2000]
                out.append(Msg(f"inbox:{p.name}", ts, False, text, "inbox", known_reply=answered))
    return out


def collect(conn: sqlite3.Connection, slug: str, base_dir: Path | None = None,
            cfg: dict[str, Any] | None = None) -> list[Msg]:
    base = base_dir or BUSINESSES_DIR
    cfg = cfg or settings(slug, base)
    row = conn.execute("SELECT id FROM businesses WHERE slug = ?", (slug,)).fetchone()
    msgs = from_telegram_bot(conn, row["id"]) if row else []
    msgs += from_exports(base / slug / "xray", cfg["owner_names"])
    msgs += from_inbox(base / slug / "inbox")
    return msgs


# ---------------------------------------------------------------- analysis

def _has(text: str, words: list[str]) -> bool:
    low = " " + re.sub(r"\s+", " ", text.lower())
    return any(re.search(r"[\s\W]" + re.escape(w), low) for w in words)


def inquiries(msgs: list[Msg], cfg: dict[str, Any]) -> list[Inquiry]:
    start, end = cfg["_hours"]
    offset = timedelta(hours=float(cfg["utc_offset"]))
    by_thread: dict[str, list[Msg]] = {}
    for m in msgs:
        by_thread.setdefault(m.thread, []).append(m)
    out = []
    for thread, items in by_thread.items():
        items.sort(key=lambda m: m.ts)
        i = 0
        while i < len(items):
            m = items[i]
            if m.owner:
                i += 1
                continue
            # one inquiry = a burst of customer messages until the business answers (or a long silence)
            text = [m.text]
            j = i + 1
            while j < len(items) and not items[j].owner and items[j].ts - items[j - 1].ts < NEW_CONVERSATION:
                text.append(items[j].text)
                j += 1
            reply = items[j] if j < len(items) and items[j].owner else None
            body = " ".join(text)
            local_hour = (m.ts + offset).hour
            in_hours = start <= local_hour < end if start < end else not (end <= local_hour < start)
            if m.known_reply is not None:          # inbox: answered or not, time unknown
                answered, delay = m.known_reply, None
            else:
                answered = reply is not None
                delay = (reply.ts - m.ts).total_seconds() / 60 if reply else None
            out.append(Inquiry(thread, m.ts, body[:500], m.source, _has(body, INTENT), _has(body, PRICE_WORDS),
                               not in_hours, delay, answered))
            i = j
    return sorted(out, key=lambda q: q.ts)


def analyse(business: str, msgs: list[Msg], cfg: dict[str, Any], now: datetime | None = None) -> Report:
    now = now or datetime.now(timezone.utc)
    since = now - timedelta(days=int(cfg["days"]))
    qs = [q for q in inquiries(msgs, cfg) if q.ts >= since]
    rep = Report(business=business, settings={k: v for k, v in cfg.items() if not k.startswith("_")})
    rep.sources = dict(Counter(q.source for q in qs))
    if not qs:
        return rep
    rep.period_from, rep.period_to = qs[0].ts.date().isoformat(), qs[-1].ts.date().isoformat()
    leads = [q for q in qs if q.lead] or []
    slow_min = float(cfg["slow_minutes"])
    rep.inquiries, rep.leads = len(qs), len(leads)
    rep.unanswered_leads = sum(not q.answered for q in leads)
    rep.slow_leads = sum(q.answered and q.delay_min is not None and q.delay_min > slow_min for q in leads)
    rep.after_hours_leads = sum(q.after_hours for q in leads)
    rep.after_hours_unanswered = sum(q.after_hours and not q.answered for q in leads)
    rep.price_questions = sum(q.price_question for q in qs)
    delays = [q.delay_min for q in qs if q.delay_min is not None]
    rep.median_delay_min = round(statistics.median(delays), 1) if delays else None
    rep.lost_customers = round((rep.unanswered_leads + SLOW_LOSS * rep.slow_leads) * cfg["conversion"], 1)
    rep.lost_money = round(rep.lost_customers * cfg["average_order"], 2)

    f = rep.findings
    if rep.unanswered_leads:
        f.append({"key": "unanswered", "count": rep.unanswered_leads, "fix": "ai-operator",
                  "text": f"{rep.unanswered_leads} interested customers never got an answer."})
    if rep.after_hours_leads:
        f.append({"key": "after_hours", "count": rep.after_hours_leads, "fix": "ai-operator",
                  "text": f"{rep.after_hours_leads} interested customers wrote outside your working hours "
                          f"({cfg['work_hours']}); {rep.after_hours_unanswered} of them got no answer."})
    if rep.slow_leads:
        f.append({"key": "slow", "count": rep.slow_leads, "fix": "ai-operator",
                  "text": f"{rep.slow_leads} interested customers waited more than {int(slow_min)} minutes for a reply."})
    if rep.price_questions >= 3:
        f.append({"key": "price_questions", "count": rep.price_questions, "fix": "knowledge",
                  "text": f"Customers asked about prices {rep.price_questions} times. Put your prices in the "
                          "business knowledge once and every answer can include them."})
    lost = [q for q in leads if not q.answered][:5]
    rep.examples = [{"when": (q.ts + timedelta(hours=float(cfg["utc_offset"]))).strftime("%d.%m %H:%M"),
                     "where": q.source, "text": q.text[:160]} for q in lost]
    return rep


def fixes(rep: Report) -> list[str]:
    """Library agents that fix the findings (in order, no repeats)."""
    out = []
    for fnd in rep.findings:
        if fnd["fix"] not in out and fnd["fix"] != "knowledge":
            out.append(fnd["fix"])
    return out


# ---------------------------------------------------------------- output

def _money(x: float, cur: str) -> str:
    return f"{x:,.0f} {cur}".replace(",", " ")


def headline(rep: Report) -> str:
    if not rep.inquiries:
        return "No customer messages found yet. Connect your Telegram bot or drop a chat export into the xray folder."
    if not rep.findings:
        return f"Good news: all {rep.leads} interested customers got a fast answer."
    s = rep.settings
    if rep.lost_money:
        return (f"You lost about {rep.lost_customers:g} customers, roughly {_money(rep.lost_money, s['currency'])}, "
                f"between {rep.period_from} and {rep.period_to}.")
    return (f"You lost about {rep.lost_customers:g} customers between {rep.period_from} and {rep.period_to}. "
            "Add your average order (xray: average_order in business.yaml) to see it in money.")


def markdown(rep: Report) -> str:
    s = rep.settings
    lines = [f"# Money X-Ray: {rep.business}", "", f"**{headline(rep)}**", ""]
    if rep.inquiries:
        lines += ["## What we counted",
                  f"- Conversations: {rep.inquiries} ({', '.join(f'{k}: {v}' for k, v in rep.sources.items())})",
                  f"- Interested customers (asked price, order, address...): {rep.leads}",
                  f"- Never answered: {rep.unanswered_leads}",
                  f"- Answered late (over {s['slow_minutes']} min): {rep.slow_leads}",
                  f"- Wrote outside working hours ({s['work_hours']}): {rep.after_hours_leads}",
                  f"- Typical reply time: {rep.median_delay_min if rep.median_delay_min is not None else '-'} min", ""]
        if rep.findings:
            lines += ["## Where the money goes"] + [f"- {f['text']}" for f in rep.findings] + [""]
        if rep.examples:
            lines += ["## Customers nobody answered (examples)"]
            lines += [f"- {e['when']} ({e['where']}): \"{e['text']}\"" for e in rep.examples] + [""]
        lines += ["## How the estimate is calculated",
                  f"(never answered {rep.unanswered_leads} + late {rep.slow_leads} x {SLOW_LOSS}) "
                  f"x {s['conversion']} who usually buy = {rep.lost_customers:g} customers",
                  f"{rep.lost_customers:g} x average order {_money(s['average_order'], s['currency'])} "
                  f"= {_money(rep.lost_money, s['currency'])}",
                  "This is an estimate from your own chats. Change average_order and conversion in business.yaml "
                  "(section xray) to match your numbers.", ""]
        if fixes(rep):
            lines += ["## Fix", "An AI Operator drafts a reply to every customer within a minute, day and night, "
                      "in the customer's language. You approve each reply with one tap."]
    return "\n".join(lines).strip() + "\n"


def run(conn: sqlite3.Connection, slug: str, base_dir: Path | None = None, now: datetime | None = None) -> tuple[Report, Path]:
    """Analyse, save the report next to the business's other outputs and record it in the database."""
    base = base_dir or BUSINESSES_DIR
    row = conn.execute("SELECT id, name FROM businesses WHERE slug = ?", (slug,)).fetchone()
    if row is None:
        raise ValueError(f"Business '{slug}' not found.")
    cfg = settings(slug, base)
    rep = analyse(row["name"], collect(conn, slug, base, cfg), cfg, now=now)
    day = (now or datetime.now(timezone.utc)).date().isoformat()
    path = base / slug / "outputs" / "xray" / f"xray-{day}.md"
    write_text_atomic(path, markdown(rep))
    write_text_atomic(path.with_suffix(".json"), json.dumps(rep.as_dict(), ensure_ascii=False, indent=2))
    conn.execute("INSERT INTO xray_reports (business_id, created_at, lost_customers, lost_money, currency, data) "
                 "VALUES (?, ?, ?, ?, ?, ?)", (row["id"], db.now(), rep.lost_customers, rep.lost_money,
                                                cfg["currency"], json.dumps(rep.as_dict(), ensure_ascii=False)))
    conn.commit()
    db.log_action(conn, "factory", "xray_done", {"business": slug, "inquiries": rep.inquiries,
                                                 "lost_customers": rep.lost_customers, "lost_money": rep.lost_money})
    return rep, path


def latest(conn: sqlite3.Connection, business_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM xray_reports WHERE business_id = ? ORDER BY id DESC LIMIT 1",
                       (business_id,)).fetchone()
    return json.loads(row["data"]) | {"created_at": row["created_at"]} if row else None


def apply_fix(conn: sqlite3.Connection, slug: str, base_dir: Path | None = None) -> list[str]:
    """The "Stop this" button: add the fixing agents to the business's team, approved, and build them.
    The owner's click is the approval. Agents already on the team are kept as they are."""
    from . import agent_library, designer, generator

    base = base_dir or BUSINESSES_DIR
    data = latest(conn, conn.execute("SELECT id FROM businesses WHERE slug = ?", (slug,)).fetchone()["id"])
    if not data:
        raise ValueError("Run the X-Ray first.")
    keys = []
    for f in data.get("findings", []):
        if f["fix"] != "knowledge" and f["fix"] not in keys:
            keys.append(f["fix"])
    if not keys:
        return []
    try:
        team = designer.load_proposal(slug, base)
    except FileNotFoundError:
        team = []
    have = {a.get("library_key") or a["slug"] for a in team}
    library = {a["key"]: a for a in agent_library.load_library()}
    added = []
    for k in keys:
        if k in have or k not in library:
            continue
        agent = agent_library._to_agent(library[k], "Money X-Ray: customers were waiting for answers.")
        team.append(agent)
        added.append(agent["slug"])
    approved = [a["slug"] for a in team if a.get("approved")] + added
    designer.save_proposal(conn, slug, team, base)
    designer.approve(conn, slug, approved, base)
    generator.generate(conn, slug, base)
    db.log_action(conn, "user", "xray_fix_applied", {"business": slug, "added": added})
    return added
