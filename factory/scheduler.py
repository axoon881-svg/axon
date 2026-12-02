"""Auto-run and the evening report.

- Agents whose schedule is "daily" run by themselves at 09:00, "weekly" ones on Mondays at 09:00
  (local time: Uzbekistan and Kazakhstan are both UTC+5). "manual" agents only run when the owner presses Run.
- At 20:00 the owner gets a short report in Telegram (through the business's own bot): what the agents did today
  and what waits for approval.
- Both only for businesses whose subscription is active and whose owner left the switch on.
Runs happen one at a time in a background thread so a laptop CPU is never overloaded.
"""
from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

import yaml

from . import billing, db

LOCAL = timezone(timedelta(hours=5))
RUN_HOUR, REPORT_HOUR = 9, 20

R = {  # report texts, in the bot's language
    "title": {"en": "📊 Evening report · {name} · {date}", "ru": "📊 Вечерний отчёт · {name} · {date}",
              "kk": "📊 Кешкі есеп · {name} · {date}", "uz": "📊 Kechki hisobot · {name} · {date}"},
    "runs": {"en": "Agent runs today: {done} done, {failed} with errors", "ru": "Запусков агентов сегодня: {done} готово, {failed} с ошибкой",
             "kk": "Бүгінгі іске қосулар: {done} дайын, {failed} қатемен", "uz": "Bugungi ishga tushirishlar: {done} tayyor, {failed} xato bilan"},
    "files": {"en": "New documents: {n}", "ru": "Новых документов: {n}", "kk": "Жаңа құжаттар: {n}", "uz": "Yangi hujjatlar: {n}"},
    "tg": {"en": "Telegram: {sent} replies sent, {pending} drafts wait for you", "ru": "Telegram: отправлено ответов {sent}, ждут вас {pending}",
           "kk": "Telegram: {sent} жауап жіберілді, {pending} жоба сізді күтуде", "uz": "Telegram: {sent} ta javob yuborildi, {pending} ta qoralama sizni kutmoqda"},
    "drafts": {"en": "Drafts to approve in the portal: {n}", "ru": "Черновиков на утверждение в кабинете: {n}",
               "kk": "Кабинетте бекітуді күтетін жобалар: {n}", "uz": "Kabinetda tasdiqlash kutayotgan qoralamalar: {n}"},
    "quiet": {"en": "A quiet day: nothing new.", "ru": "Тихий день: ничего нового.", "kk": "Тыныш күн: жаңалық жоқ.", "uz": "Sokin kun: yangilik yo‘q."},
    "tomorrow": {"en": "Tomorrow at 9:00: {agents}", "ru": "Завтра в 9:00: {agents}", "kk": "Ертең 9:00-де: {agents}", "uz": "Ertaga 9:00 da: {agents}"},
}


def r(key: str, lang: str, **kw) -> str:
    return (R[key].get(lang) or R[key]["en"]).format(**kw)


# ---------------------------------------------------------------- settings

def settings(conn: sqlite3.Connection, business_id: int) -> dict:
    row = conn.execute("SELECT * FROM business_settings WHERE business_id = ?", (business_id,)).fetchone()
    return {"autorun": bool(row["autorun"]) if row else True, "report": bool(row["report"]) if row else True,
            "last_report": row["last_report"] if row else ""}


def save_settings(conn: sqlite3.Connection, business_id: int, autorun: bool, report: bool) -> None:
    conn.execute("""INSERT INTO business_settings (business_id, autorun, report) VALUES (?, ?, ?)
                    ON CONFLICT(business_id) DO UPDATE SET autorun = excluded.autorun, report = excluded.report""",
                 (business_id, int(autorun), int(report)))
    conn.commit()
    db.log_action(conn, "user", "automation_saved", {"business_id": business_id, "autorun": autorun, "report": report})


# ---------------------------------------------------------------- when is an agent due?

def schedule_of(config_path: str) -> str:
    try:
        return str(yaml.safe_load(Path(config_path).read_text(encoding="utf-8")).get("schedule", "manual")).lower()
    except Exception:
        return "manual"


def slot_start(schedule: str, now_local: datetime) -> datetime | None:
    """The most recent moment this schedule wanted a run (None = never, or not yet today)."""
    today9 = now_local.replace(hour=RUN_HOUR, minute=0, second=0, microsecond=0)
    if schedule == "daily":
        return today9 if now_local >= today9 else today9 - timedelta(days=1)
    if schedule == "weekly":
        monday9 = today9 - timedelta(days=now_local.weekday())
        return monday9 if now_local >= monday9 else monday9 - timedelta(days=7)
    return None


def next_run(schedule: str, now_local: datetime) -> datetime | None:
    s = slot_start(schedule, now_local)
    if s is None:
        return None
    return s + (timedelta(days=1) if schedule == "daily" else timedelta(days=7))


def _active(conn: sqlite3.Connection, business_id: int) -> bool:
    b = conn.execute("SELECT client_id FROM businesses WHERE id = ?", (business_id,)).fetchone()
    if b is None or b["client_id"] is None:
        return False  # businesses made by the owner from the dashboard are run by hand there
    return billing.entitlement(conn, b["client_id"])["active"]


def due_agents(conn: sqlite3.Connection, now: datetime | None = None) -> list[sqlite3.Row]:
    now_local = (now or datetime.now(timezone.utc)).astimezone(LOCAL)
    out = []
    for a in conn.execute("SELECT * FROM agents WHERE status = 'stopped' ORDER BY id").fetchall():
        slot = slot_start(schedule_of(a["config_path"]), now_local)
        if slot is None or slot < a_created(a):
            continue  # manual agent, or created after this slot (it waits for the next one)
        if not settings(conn, a["business_id"])["autorun"] or not _active(conn, a["business_id"]):
            continue
        last = conn.execute("SELECT MAX(started_at) FROM runs WHERE agent_id = ?", (a["id"],)).fetchone()[0]
        if last and datetime.fromisoformat(last).astimezone(LOCAL) >= slot:
            continue  # already ran in this slot (by hand or automatically)
        out.append(a)
    return out


def a_created(a: sqlite3.Row) -> datetime:
    try:
        return datetime.fromisoformat(a["created_at"]).astimezone(LOCAL)
    except (TypeError, ValueError):
        return datetime(2000, 1, 1, tzinfo=LOCAL)


def run_due(conn: sqlite3.Connection, run_fn: Callable[[str], object], now: datetime | None = None) -> list[str]:
    ran = []
    for a in due_agents(conn, now):
        db.log_action(conn, "scheduler", "auto_run", {"agent": a["slug"], "business_id": a["business_id"]})
        run_fn(a["config_path"])
        ran.append(a["slug"])
    return ran


# ---------------------------------------------------------------- evening report

def build_report(conn: sqlite3.Connection, business_id: int, now: datetime | None = None, lang: str = "en") -> str:
    now_local = (now or datetime.now(timezone.utc)).astimezone(LOCAL)
    start = now_local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc).isoformat(timespec="seconds")
    b = conn.execute("SELECT name FROM businesses WHERE id = ?", (business_id,)).fetchone()
    runs = conn.execute("""SELECT r.status, COUNT(*) FROM runs r JOIN agents a ON a.id = r.agent_id
                           WHERE a.business_id = ? AND r.started_at >= ? GROUP BY r.status""", (business_id, start)).fetchall()
    rc = {s: n for s, n in runs}
    files = conn.execute("""SELECT COUNT(*) FROM outputs o JOIN runs r ON r.id = o.run_id JOIN agents a ON a.id = r.agent_id
                            WHERE a.business_id = ? AND o.created_at >= ? AND o.kind != 'draft'""", (business_id, start)).fetchone()[0]
    drafts = conn.execute("""SELECT COUNT(*) FROM approvals ap JOIN runs r ON r.id = ap.run_id JOIN agents a ON a.id = r.agent_id
                             WHERE a.business_id = ? AND ap.status = 'pending'""", (business_id,)).fetchone()[0]
    tg_sent = conn.execute("SELECT COUNT(*) FROM tg_drafts WHERE business_id = ? AND status = 'sent' AND decided_at >= ?",
                           (business_id, start)).fetchone()[0]
    tg_pending = conn.execute("SELECT COUNT(*) FROM tg_drafts WHERE business_id = ? AND status = 'pending'", (business_id,)).fetchone()[0]
    lines = [r("title", lang, name=b["name"] if b else "", date=now_local.strftime("%d.%m"))]
    if rc:
        lines.append("• " + r("runs", lang, done=rc.get("done", 0), failed=rc.get("failed", 0)))
    if files:
        lines.append("• " + r("files", lang, n=files))
    if tg_sent or tg_pending:
        lines.append("• " + r("tg", lang, sent=tg_sent, pending=tg_pending))
    if drafts:
        lines.append("• " + r("drafts", lang, n=drafts))
    if len(lines) == 1:
        lines.append(r("quiet", lang))
    tomorrow = (now_local + timedelta(days=1)).replace(hour=RUN_HOUR, minute=0)
    names = [a["name"] for a in conn.execute("SELECT * FROM agents WHERE business_id = ?", (business_id,))
             if (nr := slot_start(schedule_of(a["config_path"]), tomorrow)) is not None and nr.date() == tomorrow.date()]
    if names and settings(conn, business_id)["autorun"]:
        lines.append("\n" + r("tomorrow", lang, agents=", ".join(names)))
    return "\n".join(lines)


def send_reports(conn: sqlite3.Connection, now: datetime | None = None, sender: Callable | None = None) -> list[int]:
    """Send today's report to every owner who linked their bot, once a day after REPORT_HOUR."""
    from . import telegram_bot
    sender = sender or (lambda bot, text: telegram_bot.call(bot["token"], "sendMessage", chat_id=bot["owner_chat_id"], text=text))
    now_local = (now or datetime.now(timezone.utc)).astimezone(LOCAL)
    if now_local.hour < REPORT_HOUR:
        return []
    today = now_local.date().isoformat()
    sent = []
    for bot in conn.execute("SELECT * FROM telegram_bots WHERE enabled = 1 AND owner_chat_id IS NOT NULL").fetchall():
        s = settings(conn, bot["business_id"])
        if not s["report"] or s["last_report"] == today or not _active(conn, bot["business_id"]):
            continue
        try:
            sender(bot, build_report(conn, bot["business_id"], now, bot["lang"] or "en"))
        except Exception as e:  # a failed send is retried on the next tick
            db.log_action(conn, "scheduler", "report_failed", {"business_id": bot["business_id"], "error": str(e)[:200]})
            continue
        conn.execute("""INSERT INTO business_settings (business_id, last_report) VALUES (?, ?)
                        ON CONFLICT(business_id) DO UPDATE SET last_report = excluded.last_report""", (bot["business_id"], today))
        conn.commit()
        db.log_action(conn, "scheduler", "report_sent", {"business_id": bot["business_id"]})
        sent.append(bot["business_id"])
    return sent


# ---------------------------------------------------------------- background loop

def run_forever(db_path, stop: threading.Event, interval: float = 60.0) -> None:
    from . import runner
    while not stop.is_set():
        conn = db.connect(db_path)
        try:
            run_due(conn, lambda cfg: runner.run_agent(Path(cfg), conn=conn))
            send_reports(conn)
        except Exception as e:  # never let the scheduler take the website down
            try:
                db.log_action(conn, "scheduler", "tick_failed", {"error": str(e)[:300]})
            except Exception:
                pass
        finally:
            conn.close()
        stop.wait(interval)


def start_background(db_path) -> threading.Event:
    stop = threading.Event()
    threading.Thread(target=run_forever, args=(db_path, stop), name="scheduler", daemon=True).start()
    return stop
