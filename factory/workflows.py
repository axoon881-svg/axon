"""Guided workflows for small local models (PROVIDER=ollama).

A 3-4B model on a laptop can't reliably plan a 20-step job on its own. Here the CODE runs the steps
(search, filter, open pages, extract published contacts, save) and the model only does small,
checkable jobs (judge a page, write a reason, draft a message). Every action still goes through
factory.tools (logged, same safety rules: drafts only, nothing is ever sent).

An agent uses a workflow when its agent.yaml has `workflow: <name>` and the provider is Ollama.
With Claude (PROVIDER=anthropic) agents use the free agent loop in runner.py.
"""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from openpyxl import load_workbook

from . import db, llm, tools
from .tools import web_search
from .tools.read_files import business_root

StopCheck = Callable[[], None]

LEAD_COLUMNS = ["name", "website", "country", "industry", "contact", "source", "reason_fit"]
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,24}")
# Sites that list companies but aren't companies themselves (or aren't leads).
SKIP_DOMAINS = (
    "linkedin.", "facebook.", "instagram.", "twitter.", "x.com", "youtube.", "tiktok.", "wikipedia.", "reddit.",
    "quora.", "medium.com", "yelp.", "tripadvisor.", "yellowpages", "goldenpages", "uzbekistanyp", "kompass.",
    "crunchbase.", "glassdoor.", "indeed.", "hh.", "clutch.co", "zoominfo.", "dnb.com", "bloomberg.", "forbes.",
    "google.", "apple.com", "amazon.", "poidata", "2gis.", "yandex.", "uzbeksource", "bayt.", "tracxn.", "gov.",
    ".gov", "statista.", "ibisworld.", "mordorintelligence.", "researchandmarkets.", "europages.", "made-in-",
    "alibaba.", "bing.com", "duckduckgo.", "pinterest.", "trustpilot.", "sahibinden.", "hepsiemlak.", "olx.",
    "propertyfinder.", "bayut.", "dubizzle.", "krisha.kz", "uybor.uz", "news", "blog", "magazine", "list", "top-",
    "ranking", "directory", "f6s.", "owler.", "cbinsights.", "angel.co", "wellfound.", "ycombinator.",
    "yp.com", "yellow", "edarabia", "schoolsdubai", "whichschooladvisor", "world-schools", "catalog", "spravochnik",
    "rating", "reviews", "compare", "guide", "portal", "kariyer", "jooble", "ilan", "companies.", "wikicity", "atlas",
    # Large international brands are not SME leads.
    "sothebysrealty", "remax.", "century21", "coldwellbanker", "kw.com", "engelvoelkers", "savills.", "knightfrank.",
    "cbre.", "jll.", "berlitz.", "britishcouncil.", "ef.com", "wallstreetenglish",
)


def _log(ctx: tools.ToolContext, action: str, detail: dict[str, Any]) -> None:
    db.log_action(ctx.conn, ctx.agent_slug, action, {"run_id": ctx.run_id, **detail})


def _ask_json(cfg: dict[str, Any], ctx: tools.ToolContext, prompt: str, system: str) -> dict[str, Any]:
    """One small JSON-only model call. Returns {} if the model's answer isn't usable."""
    try:
        data = llm.ask_json(prompt, system=system, provider=ctx.provider, model=cfg.get("ollama_model"))
    except llm.LLMError as e:
        if "not running" in str(e) or "no model" in str(e):
            raise
        _log(ctx, "model_json_error", {"error": str(e)[:200]})
        return {}
    _log(ctx, "model_step", {"keys": sorted(data)[:8] if isinstance(data, dict) else type(data).__name__})
    return data if isinstance(data, dict) else {}


def _ask_text(cfg: dict[str, Any], ctx: tools.ToolContext, prompt: str, system: str) -> str:
    reply = llm.ask(prompt, system=system, provider=ctx.provider, model=cfg.get("ollama_model"))
    _log(ctx, "model_step", {"chars": len(reply.text)})
    return reply.text


def clean_markdown(text: str) -> str:
    """Remove ```markdown fences and a leading top-level title that small models like to add."""
    t = re.sub(r"<\|?/?[a-z_]{3,30}\|?>", "", (text or "")).strip()
    t = re.sub(r"^```[a-zA-Z]*\s*\n", "", t)
    t = re.sub(r"\n```\s*$", "", t).replace("```markdown", "").replace("```", "")
    lines = t.strip().splitlines()
    while lines and (lines[0].startswith("# ") or not lines[0].strip()):
        lines.pop(0)
    return "\n".join(lines).strip()


def _domain(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def _is_candidate(url: str, title: str) -> bool:
    text = (url + " " + title).lower()
    return url.startswith("http") and not any(s in text for s in SKIP_DOMAINS)


def _emails(text: str, site_domain: str) -> list[str]:
    found = []
    for e in EMAIL_RE.findall(text):
        e = e.strip(".").lower()
        if e.endswith((".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg")) or "example" in e or "sentry" in e or "wix" in e:
            continue
        if e not in found:
            found.append(e)
    # Prefer addresses on the company's own domain.
    found.sort(key=lambda e: 0 if site_domain and e.endswith(site_domain.split(":")[0]) else 1)
    return found


def _contact_link(page_text: str) -> str | None:
    m = re.search(r"Contact/about links:\n(.+)", page_text, re.S)
    if not m:
        return None
    for line in m.group(1).splitlines():
        href = line.split("->")[-1].strip()
        if "contact" in line.lower() and not href.startswith(("mailto:", "tel:")):
            return href
    return None


def _knowledge(ctx: tools.ToolContext | None) -> str:
    """The owner's business knowledge (prices, FAQ, contacts, rules), read fresh at run time."""
    if ctx is None or getattr(ctx, "conn", None) is None:
        return ""
    from . import knowledge
    try:
        return knowledge.text(ctx.conn, slug=ctx.business_slug)
    except Exception:  # never let a knowledge problem stop a run
        return ""


def _clarifications_text(cfg: dict[str, Any]) -> str:
    s = cfg.get("system_prompt", "")
    m = re.search(r"Owner's clarifications:\n(.*?)\n\n", s, re.S)
    return m.group(1).strip() if m else ""


def _biz(cfg: dict[str, Any]) -> tuple[str, str, str]:
    """(business name, what it does, tone) taken from the agent's generated system prompt."""
    s = cfg.get("system_prompt", "")
    name = re.search(r"an AI agent working for (.+?)\.\n", s)
    about = re.search(r"About the business: (.*)", s)
    tone = re.search(r"(?im)^- [^\n]*tone[^\n]*-> (.+)$", s)
    return (name.group(1) if name else cfg.get("business", "our company"),
            about.group(1).strip() if about else "",
            tone.group(1).strip() if tone else "professional but friendly")


def _existing_leads(path: Path) -> tuple[set[str], list[dict[str, str]]]:
    if not path.exists():
        return set(), []
    ws = load_workbook(path, read_only=True).active
    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        return set(), []
    header = [str(h) for h in rows[0]]
    leads = [dict(zip(header, ["" if v is None else str(v) for v in r])) for r in rows[1:]]
    return {_domain(l.get("website", "")) for l in leads if l.get("website")}, leads


# ---------------------------------------------------------------- Lead Finder

COUNTRY_ALIASES = {
    "türkiye": ("turkey", "türkiye", "turkiye", "istanbul", "ankara", "izmir"),
    "uzbekistan": ("uzbekistan", "o'zbekiston", "tashkent", "samarkand", "samarqand", "bukhara", "nukus"),
    "kazakhstan": ("kazakhstan", "qazaqstan", "almaty", "astana", "shymkent"),
    "uae": ("uae", "united arab emirates", "emirates", "dubai", "abu dhabi", "sharjah"),
}


def _country_ok(country: str, site: str, targets: list[str]) -> bool:
    """True if the lead's country (or its website's country domain) is one of the owner's target countries."""
    if not targets:
        return True
    text = (country or "").lower()
    tld = {"tr": "türkiye", "uz": "uzbekistan", "kz": "kazakhstan", "ae": "uae"}.get(_domain(site).rsplit(".", 1)[-1])
    for t in targets:
        key = t.lower()
        aliases = COUNTRY_ALIASES.get(key, (key,))
        if any(a in text for a in aliases) or tld == key:
            return True
    return False


def _is_competitor(verdict: dict[str, Any]) -> bool:
    """Only the company's own name/industry decides. (Small models' yes/no 'is it a consultancy?' is unreliable.)"""
    text = f"{verdict.get('company_name', '')} {verdict.get('industry', '')}".lower()
    return any(k in text for k in ("consult", "консалт", "консульт", "danışman", "advisory"))


DIRECTORY_WORDS = ("directory", "guide", "portal", "catalog", "catalogue", "yellow pages", "listing", "marketplace",
                   "b2b platform", "aggregator", "справочник", "каталог", "rehber")


def _is_directory(verdict: dict[str, Any]) -> bool:
    text = " ".join(str(verdict.get(k, "")) for k in ("company_name", "industry", "reason_fit")).lower()
    return any(w in text for w in DIRECTORY_WORDS) or str(verdict.get("company_name", "")).lower().endswith("yp")


def lead_finder(cfg: dict[str, Any], ctx: tools.ToolContext, task: str, check_stop: StopCheck) -> str:
    target = int(cfg.get("target_leads", 10))
    per_query = int(cfg.get("max_leads_per_query", 2))
    targets = [str(c) for c in cfg.get("target_countries") or []]
    leads_path = ctx.output_dir / "leads.xlsx"
    known, _ = _existing_leads(leads_path)
    clar = _clarifications_text(cfg)

    # 1. Search queries: from agent.yaml if given, else let the model propose them from the owner's answers.
    queries = list(cfg.get("search_queries") or [])
    if not queries:
        data = _ask_json(cfg, ctx,
                         f"Owner's focus:\n{clar}\n\nWrite 8 short web search queries (3-6 words each) that find the "
                         "websites of individual small or medium companies (not lists, not news) in these countries "
                         "and industries. Mix countries and industries. Use city names. "
                         'Return {"queries": ["...", "..."]}.',
                         system="You write precise web search queries.")
        queries = [str(q) for q in data.get("queries", []) if str(q).strip()][:10]
    if not queries:
        queries = ["small business consulting client " + clar[:80]]

    # 2. Search and collect candidate company websites.
    candidates: list[dict[str, str]] = []
    seen = set(known)
    for q in queries:
        check_stop()
        try:
            results = web_search.search(q)
            _log(ctx, "tool:web_search", {"input": {"query": q}, "ok": True, "result": f"{len(results)} results"})
        except tools.ToolError as e:
            _log(ctx, "tool:web_search", {"input": {"query": q}, "ok": False, "result": str(e)})
            continue
        for r in results:
            d = _domain(r["url"])
            if d and d not in seen and _is_candidate(r["url"], r["title"]):
                seen.add(d)
                candidates.append({**r, "query": q, "home": f"{urlparse(r['url']).scheme}://{urlparse(r['url']).netloc}/"})

    # 3. Check each candidate: open the site, extract published contacts, let the model judge the fit.
    #    Interleave queries (1st result of each query, then 2nd...) and cap leads per query for variety.
    by_query: dict[str, list[dict[str, str]]] = {}
    for c in candidates:
        by_query.setdefault(c["query"], []).append(c)
    ordered = [c for rank in range(max((len(v) for v in by_query.values()), default=0))
               for v in by_query.values() if rank < len(v) for c in [v[rank]]]
    per_query_count: dict[str, int] = {}
    new_rows: list[list[str]] = []
    checked = 0
    for c in ordered:
        if len(new_rows) >= target or checked >= target * 4:
            break
        if per_query_count.get(c["query"], 0) >= per_query:
            continue
        check_stop()
        checked += 1
        page, err = tools.execute("web_read", {"url": c["home"]}, ctx)
        if err:
            continue
        verdict = _ask_json(cfg, ctx,
                            f"Owner's focus:\n{clar}\n\nWebsite: {c['home']}\nSearch result: {c['title']} - {c['snippet']}\n\n"
                            f"Page text:\n{page[:3000]}\n\n"
                            "Is this the official website of ONE small or medium company (not a list, directory, news "
                            "site, marketplace, government or big corporation) that could need business consulting? "
                            'Return {"is_company": true/false, "is_consulting_firm": true/false, "company_name": "...", '
                            '"country": "...", "industry": "...", "reason_fit": "one concrete sentence: a fact from '
                            'the page and the consulting service it suggests"}.',
                            system="You qualify sales leads for a consulting firm. Be strict and factual.")
        reason = None
        if not verdict.get("is_company") or not str(verdict.get("company_name", "")).strip():
            reason = "not a single SME company"
        elif _is_competitor(verdict):
            reason = "is a consulting firm (competitor)"
        elif _is_directory(verdict):
            reason = "is a directory or guide, not a company"
        elif not _country_ok(str(verdict.get("country", "")), c["home"], targets):
            reason = f"outside target countries ({verdict.get('country')})"
        if reason:
            _log(ctx, "lead_rejected", {"site": c["home"], "reason": reason})
            continue
        per_query_count[c["query"]] = per_query_count.get(c["query"], 0) + 1
        emails = _emails(page, _domain(c["home"]))
        contact = emails[0] if emails else ""
        if not contact:
            link = _contact_link(page)
            if link:
                url = link if link.startswith("http") else c["home"].rstrip("/") + "/" + link.lstrip("/")
                contact_page, cerr = tools.execute("web_read", {"url": url}, ctx)
                emails = [] if cerr else _emails(contact_page, _domain(c["home"]))
                contact = emails[0] if emails else f"contact page: {url}"
        new_rows.append([
            str(verdict.get("company_name")).strip()[:120], c["home"], str(verdict.get("country", "")).strip()[:60],
            str(verdict.get("industry", "")).strip()[:80], contact or "(none published)", f"search: {c['query']}",
            str(verdict.get("reason_fit", "")).strip()[:300],
        ])
        _log(ctx, "lead_accepted", {"site": c["home"], "name": new_rows[-1][0]})

    # 4. Save.
    if new_rows:
        text, err = tools.execute("spreadsheet_export", {"filename": "leads", "columns": LEAD_COLUMNS,
                                                          "rows": new_rows, "mode": "append"}, ctx)
        if err:
            raise llm.LLMError(text)
    lines = [f"- {r[0]} ({r[2]}, {r[3]}): {r[1]}  contact: {r[4]}" for r in new_rows]
    return (f"Found {len(new_rows)} new leads (checked {checked} of {len(candidates)} candidate sites from "
            f"{len(queries)} searches).\n" + "\n".join(lines))


# ---------------------------------------------------------------- Proposal Writer

def _language_for(country: str) -> str:
    c = country.lower()
    if "turk" in c or "türk" in c:
        return "Turkish"
    if "uzbek" in c or "kazakh" in c or "russia" in c:
        return "Russian"
    return "English"


def proposal_writer(cfg: dict[str, Any], ctx: tools.ToolContext, task: str, check_stop: StopCheck) -> str:
    root = business_root(ctx)
    _, leads = _existing_leads(root / "outputs" / "lead-finder" / "leads.xlsx")
    if not leads:
        return "No leads yet. Run the Lead Finder first."
    docs = ctx.output_dir / "documents"
    done = {p.stem for p in docs.glob("proposal-*.md")} if docs.exists() else set()
    limit = int(cfg.get("max_leads_per_run", 5))
    who, about, tone = _biz(cfg)
    made = []
    for lead in leads:
        if len(made) >= limit:
            break
        slug = "proposal-" + re.sub(r"[^\w-]+", "_", lead.get("name", "lead")).strip("_")[:60]
        if slug in done:
            continue
        check_stop()
        page, err = tools.execute("web_read", {"url": lead.get("website", "")}, ctx)
        facts = "" if err else page[:2000]
        lang = _language_for(lead.get("country", ""))
        email = _ask_json(cfg, ctx,
                          f"We are {who}: {about}\nTone: {tone}.\n\nLead: {lead.get('name')} "
                          f"({lead.get('industry')}, {lead.get('country')}). Why they fit: {lead.get('reason_fit')}\n"
                          f"From their website:\n{facts}\n\nWrite a short outreach message in {lang} (under 130 words) "
                          "that mentions one specific fact about them and offers a free 30-minute call. No prices, no "
                          f"promises of results. Sign as '{who} team'. Do NOT include phone numbers, emails, links "
                          'or placeholders in brackets. Return {"subject": "...", "body": "..."}.',
                          system="You write warm, concise B2B outreach emails.")
        if not email.get("body"):
            continue
        to = lead.get("contact", "")
        body = re.sub(r"\[[^\]]{2,60}\]", "", tidy_reply(str(email["body"]), facts))  # drop "[Your name]"-style gaps
        tools.execute("email_draft", {"to": to if "@" in to else (to or lead.get("website", "")),
                                      "subject": str(email.get("subject", f"{who} x {lead.get('name')}")),
                                      "body": body.strip(), "language": lang,
                                      "context": f"Lead {lead.get('name')}: {lead.get('reason_fit', '')}"}, ctx)
        proposal = _ask_text(cfg, ctx,
                             f"We are {who}: {about}\nLead: {lead.get('name')} ({lead.get('industry')}, "
                             f"{lead.get('country')}). Why they fit: {lead.get('reason_fit')}\nFrom their website:\n"
                             f"{facts[:1500]}\n\nWrite a one-page service proposal in English, in Markdown, with these "
                             "headings: ## Situation we observed, ## Recommended services (2-3 bullets), "
                             "## Engagement plan (3 steps), ## Next step. No prices. Under 300 words.",
                             system="You are a senior consultant writing short, specific proposals.")
        tools.execute("save_document", {"filename": slug,
                                        "content": f"# Proposal for {lead.get('name')}\n\n{clean_markdown(proposal)}\n"}, ctx)
        made.append(f"- {lead.get('name')}: email draft ({lang}) + {slug}.md")
    if not made:
        return "Every lead already has a proposal. Run the Lead Finder for new leads."
    return f"Drafted {len(made)} outreach emails (waiting for your approval) and proposals:\n" + "\n".join(made)


# ---------------------------------------------------------------- language + reply checks

UZ_LATIN_MARKERS = ("assalomu", "rahmat", "o'z", "o‘", "g'", "g‘", "qilish", "uchun", "bormi", "kerak", "biznes reja",
                    "hurmat bilan", "yordam", "siz ")
UZ_CYRILLIC_LETTERS = set("ўқғҳЎҚҒҲ")
TURKISH_LETTERS = set("ğışĞİŞ")
PHONE_RE = re.compile(r"\+?\d[\d\s\-().]{6,}\d")
URL_RE = re.compile(r"https?://\S+|www\.\S+")


def detect_language(text: str) -> str:
    """Decide the reply language in code (small models guess wrong too often)."""
    body = "\n".join(l for l in text.splitlines() if not l.lower().startswith(("from:", "to:")))
    cyr = sum(1 for ch in body if "Ѐ" <= ch <= "ӿ")
    lat = sum(1 for ch in body if ch.isascii() and ch.isalpha())
    if cyr > lat * 0.3:
        return "Uzbek (Cyrillic script)" if any(ch in UZ_CYRILLIC_LETTERS for ch in body) else "Russian"
    low = body.lower()
    if any(ch in TURKISH_LETTERS for ch in body):
        return "Turkish"
    if sum(m in low for m in UZ_LATIN_MARKERS) >= 2:
        return "Uzbek (Latin script)"
    return "English"


def invented_contacts(reply: str, source: str) -> list[str]:
    """Phone numbers, emails or links in the reply that were NOT in the client's message."""
    found = PHONE_RE.findall(reply) + EMAIL_RE.findall(reply) + URL_RE.findall(reply)
    return [f for f in found if f.strip() not in source]


def tidy_reply(reply: str, source: str) -> str:
    """Remove invented contact details, model control tokens (e.g. <start_of_image>) and repeated sentences."""
    reply = re.sub(r"<\|?/?[a-z_]{3,30}\|?>", "", reply)
    for bad in invented_contacts(reply, source):
        reply = reply.replace(bad, "")
    seen: set[str] = set()
    lines = []
    for line in reply.strip().splitlines():
        kept = []
        for sentence in re.split(r"(?<=[.!?])[ \t]+", line):
            key = sentence.strip().lower()
            if len(key) > 3 and key in seen:
                continue
            seen.add(key)
            kept.append(sentence)
        lines.append(re.sub(r"[ \t]{2,}", " ", " ".join(kept)).rstrip())
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _reply_matches(language: str, reply: str) -> bool:
    got = detect_language(reply)
    return got.split()[0] == language.split()[0]


# ---------------------------------------------------------------- Inbox Assistant

def inbox_assistant(cfg: dict[str, Any], ctx: tools.ToolContext, task: str, check_stop: StopCheck) -> str:
    listing, err = tools.execute("inbox", {"action": "list", "message": ""}, ctx)
    if err or listing.startswith("No messages"):
        return "No messages waiting in the inbox."
    who, about, tone = _biz(cfg)
    kn = _knowledge(ctx)
    from .knowledge import prompt_block
    handled = []
    for name in [l.strip() for l in listing.splitlines() if l.strip()]:
        check_stop()
        msg, err = tools.execute("inbox", {"action": "read", "message": name}, ctx)
        if err:
            continue
        sender = EMAIL_RE.search(msg)
        language = detect_language(msg.split("\n", 1)[-1])
        reply: dict[str, Any] = {}
        for attempt in range(2):
            reply = _ask_json(cfg, ctx,
                              f"We are {who}: {about}\nTone: {tone}.{prompt_block(kn)}\nIncoming customer message:\n"
                              f"{msg[:3000]}\n\nWrite a short helpful reply (60-140 words) in {language}. Greet the "
                              "customer by name. Answer from the business knowledge when it covers the question "
                              "(prices, hours, delivery). If it doesn't, say a team member will confirm and suggest a "
                              "short call. Never promise discounts or contracts. Only use phone numbers, emails or links "
                              "that appear in the business knowledge. "
                              'Return {"subject": "Re: ...", "reply": "..."}.',
                              system=f"You are a polite, multilingual customer assistant for {who}.")
            text = str(reply.get("reply", ""))
            if text and _reply_matches(language, text) and not invented_contacts(text, msg + kn):
                break
            _log(ctx, "reply_retry", {"message": name, "attempt": attempt + 1,
                                      "wrong_language": bool(text) and not _reply_matches(language, text),
                                      "invented_contacts": invented_contacts(text, msg)[:3]})
        if not reply.get("reply"):
            continue
        tools.execute("email_draft", {"to": sender.group(0) if sender else "(sender unknown)",
                                      "subject": str(reply.get("subject", "Re: your message")),
                                      "body": tidy_reply(str(reply["reply"]), msg + kn), "language": language,
                                      "context": f"Reply to inbox message {name}"}, ctx)
        tools.execute("inbox", {"action": "done", "message": name}, ctx)
        handled.append(f"- {name}: reply drafted in {language}")
    return f"Drafted {len(handled)} replies (waiting for your approval):\n" + "\n".join(handled)


# ---------------------------------------------------------------- Market Researcher

def market_researcher(cfg: dict[str, Any], ctx: tools.ToolContext, task: str, check_stop: StopCheck) -> str:
    clar = _clarifications_text(cfg)
    who, about, _ = _biz(cfg)
    queries = list(cfg.get("search_queries") or [])
    if not queries:
        data = _ask_json(cfg, ctx,
                         f"Business: {who}: {about}\nOwner's focus:\n{clar}\n\nWrite 6 short web search queries (3-6 "
                         "words) to find this week's market trends, competitor offers and prices for this business. "
                         'Return {"queries": ["...", "..."]}.', system="You write precise web search queries.")
        queries = [str(q) for q in data.get("queries", []) if str(q).strip()][:8]
    if not queries:
        queries = [f"{about[:60]} trends", f"{about[:60]} competitors prices"]
    sources: list[dict[str, str]] = []
    for q in queries:
        check_stop()
        try:
            results = web_search.search(q, max_results=5)
            _log(ctx, "tool:web_search", {"input": {"query": q}, "ok": True, "result": f"{len(results)} results"})
        except tools.ToolError as e:
            _log(ctx, "tool:web_search", {"input": {"query": q}, "ok": False, "result": str(e)})
            continue
        for r in results:
            if r["url"] not in {s["url"] for s in sources}:
                sources.append({**r, "query": q})
    if not sources:
        raise llm.LLMError("Web search returned nothing; try again later.")

    notes = []
    for s in sources[: int(cfg.get("pages_to_read", 6))]:
        check_stop()
        page, err = tools.execute("web_read", {"url": s["url"]}, ctx)
        notes.append(f"[{len(notes) + 1}] {s['title']} ({s['url']})\n{s['snippet']}\n{'' if err else page[:1200]}")
    snippets = "\n".join(f"- {s['title']}: {s['snippet']} ({s['url']})" for s in sources[6:20])
    today = datetime.now().strftime("%Y-%m-%d")
    report = _ask_text(cfg, ctx,
                       f"Owner's focus:\n{clar}\n\nSources read this week:\n" + "\n\n".join(notes) +
                       f"\n\nMore search snippets:\n{snippets}\n\nWrite a concise weekly market report for {who} in "
                       "Markdown with these headings: ## Key trends (3-5 bullets), ## Competitor offers (a table: "
                       f"Firm | Offer | Source), ## Opportunities for {who} (3 ideas). Only use facts from the sources "
                       "and cite them like [1]. Under 450 words.",
                       system="You are a careful market analyst. Never invent facts or numbers.")
    source_list = "\n".join(f"{i}. [{s['title']}]({s['url']})" for i, s in enumerate(sources[:20], 1))
    content = f"# {who} weekly market report, {today}\n\n{clean_markdown(report)}\n\n## Sources\n{source_list}\n"
    tools.execute("save_document", {"filename": f"weekly-report-{today}", "content": content}, ctx)
    return f"Saved documents/weekly-report-{today}.md from {len(sources)} sources ({len(notes)} pages read)."


# ---------------------------------------------------------------- SMM Planner

def smm_planner(cfg: dict[str, Any], ctx: tools.ToolContext, task: str, check_stop: StopCheck) -> str:
    """A 7-day social media plan with ready-to-post captions (Instagram/Telegram). Saved as a document; nothing is posted."""
    who, about, tone = _biz(cfg)
    clar = _clarifications_text(cfg)
    language = str(cfg.get("post_language") or "the language most of this business's customers use")
    from .knowledge import prompt_block
    kn = _knowledge(ctx)
    check_stop()
    plan = _ask_text(cfg, ctx,
                     f"Business: {who}: {about}\nOwner's notes:\n{clar}\nTone: {tone}.{prompt_block(kn)}\n"
                     f"Write a 7-day social media plan for Instagram and Telegram in {language}. For each day: "
                     "## Day N: theme, then the post caption (40-90 words, ready to copy), 5 hashtags, and a one-line "
                     "photo or video idea. Mix: product, behind the scenes, customer story, offer, tips, question, "
                     "local life. Don't invent prices, addresses or phone numbers. Markdown only.",
                     system="You are a creative, practical SMM manager for small local businesses.")
    today = datetime.now().strftime("%Y-%m-%d")
    body = clean_markdown(tidy_reply(plan, about + clar + kn))
    first_day = re.search(r"(?im)^#+\s*day\s*1\b", body)
    if first_day:  # drop the model's chatty preamble ("Okay, let's get ... buzzing!")
        body = body[first_day.start():]
    content = f"# {who}: social media plan from {today}\n\n{body}\n"
    tools.execute("save_document", {"filename": f"smm-plan-{today}", "content": content}, ctx)
    days = len(re.findall(r"(?im)^#+\s*day\s*\d", content))
    return f"Saved documents/smm-plan-{today}.md with {days or 'a'} day plan of ready-to-post captions (nothing posted)."


# ---------------------------------------------------------------- Catalog engines (150+ agents)

def _doc_name(cfg: dict[str, Any]) -> str:
    return re.sub(r"[^a-z0-9-]+", "-", str(cfg.get("library_key") or cfg.get("slug") or "document").lower()).strip("-")


def writer(cfg: dict[str, Any], ctx: tools.ToolContext, task: str, check_stop: StopCheck) -> str:
    """Generic drafting engine used by most catalog agents: one brief in, one ready-to-use document out."""
    who, about, tone = _biz(cfg)
    clar = _clarifications_text(cfg)
    brief = str(cfg.get("brief") or cfg.get("role") or "Write a useful document for this business.")
    extra = task.strip()
    language = str(cfg.get("doc_language") or "the language this business's customers use (Russian if unsure)")
    kn = _knowledge(ctx)
    from .knowledge import prompt_block
    check_stop()
    text = _ask_text(cfg, ctx,
                     f"Business: {who}: {about}\nOwner's notes:\n{clar}\nTone: {tone}.\n"
                     + (f"Owner's request for this run: {extra}\n" if extra and not extra.startswith("Do one run") else "")
                     + prompt_block(kn)
                     + f"\nYour job ({cfg.get('name')}): {brief}\n\nWrite everything, headings included, in {language}, "
                     "in clean Markdown, ready to use. Be specific to this business and use the real products, prices "
                     "and contacts from the business knowledge when given. Never invent prices, phone numbers, "
                     "addresses, laws or statistics that are not in it: put a placeholder like [PRICE] or [CHECK] instead. "
                     "No preamble.",
                     system="You are a practical expert assistant for small businesses in Central Asia. You write "
                            "clear, concrete drafts that the owner reviews before use.")
    today = datetime.now().strftime("%Y-%m-%d")
    name = _doc_name(cfg)
    content = f"# {cfg.get('name')}: {who}, {today}\n\n{clean_markdown(tidy_reply(text, about + clar + kn))}\n"
    tools.execute("save_document", {"filename": f"{name}-{today}", "content": content}, ctx)
    return f"Saved documents/{name}-{today}.md (a draft for you to review)."


def researcher(cfg: dict[str, Any], ctx: tools.ToolContext, task: str, check_stop: StopCheck) -> str:
    """Generic web research engine: search, read the best pages, and write a sourced brief per the agent's brief."""
    who, about, _ = _biz(cfg)
    clar = _clarifications_text(cfg)
    brief = str(cfg.get("brief") or cfg.get("role"))
    data = _ask_json(cfg, ctx,
                     f"Business: {who}: {about}\nOwner's notes:\n{clar}\nResearch job: {brief}\n\nWrite 5 short web "
                     'search queries (3-7 words, mix Russian and English) for this job. Return {"queries": ["..."]}.',
                     system="You write precise web search queries.")
    queries = [str(q) for q in (data.get("queries") or []) if str(q).strip()][:6] or [f"{about[:50]} {brief[:40]}"]
    sources: list[dict[str, str]] = []
    for q in queries:
        check_stop()
        try:
            results = web_search.search(q, max_results=5)
            _log(ctx, "tool:web_search", {"input": {"query": q}, "ok": True, "result": f"{len(results)} results"})
        except tools.ToolError as e:
            _log(ctx, "tool:web_search", {"input": {"query": q}, "ok": False, "result": str(e)})
            continue
        for r in results:
            if r["url"] not in {s["url"] for s in sources}:
                sources.append(r)
    if not sources:
        raise llm.LLMError("Web search returned nothing; try again later.")
    notes = []
    for s in sources[: int(cfg.get("pages_to_read", 5))]:
        check_stop()
        page, err = tools.execute("web_read", {"url": s["url"]}, ctx)
        notes.append(f"[{len(notes) + 1}] {s['title']} ({s['url']})\n{s['snippet']}\n{'' if err else page[:1200]}")
    snippets = "\n".join(f"- {s['title']}: {s['snippet']} ({s['url']})" for s in sources[5:18])
    report = _ask_text(cfg, ctx,
                       f"Research job for {who}: {brief}\n\nSources:\n" + "\n\n".join(notes) +
                       f"\n\nMore snippets:\n{snippets}\n\nWrite the result in Markdown: a short summary, then the "
                       "table the job asks for, then 3 next steps for the owner. Only use facts from the sources and "
                       "cite them like [1]. Under 450 words.",
                       system="You are a careful researcher. Never invent facts, prices or dates.")
    today = datetime.now().strftime("%Y-%m-%d")
    name = _doc_name(cfg)
    source_list = "\n".join(f"{i}. [{s['title']}]({s['url']})" for i, s in enumerate(sources[:18], 1))
    content = f"# {cfg.get('name')}: {who}, {today}\n\n{clean_markdown(report)}\n\n## Sources\n{source_list}\n"
    tools.execute("save_document", {"filename": f"{name}-{today}", "content": content}, ctx)
    return f"Saved documents/{name}-{today}.md from {len(sources)} sources."


WORKFLOWS: dict[str, Callable[[dict[str, Any], tools.ToolContext, str, StopCheck], str]] = {
    "lead_finder": lead_finder,
    "proposal_writer": proposal_writer,
    "inbox_assistant": inbox_assistant,
    "market_researcher": market_researcher,
    "smm_planner": smm_planner,
    "writer": writer,
    "researcher": researcher,
}
