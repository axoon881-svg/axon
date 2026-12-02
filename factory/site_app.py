"""Public website + client portal for Axon.

    .\\.venv\\Scripts\\python.exe -m factory.site_app      ->  http://127.0.0.1:8080

Public: landing page (services, AI team vs hiring, pricing, FAQ), sign up, log in.
Client portal (/app): describe what you need -> the factory proposes agents -> approve -> agents are
created -> run them, review drafts, manage the subscription. Payments are TEST MODE or confirmed by the
owner (bank transfer / cash) until a real payment provider is connected.
"""
from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import yaml
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool

from . import (accounts, agent_library, billing, db, designer, generator, i18n, intake, knowledge, llm, payments, runner,
               scheduler, telegram_bot)
from .config import BUSINESSES_DIR, PROJECT_ROOT, get_settings

SITE_DIR = PROJECT_ROOT / "site"
COOKIE = "af_session"
_SVG = ('<svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.8" '
        'stroke-linecap="round" stroke-linejoin="round">{}</svg>')
SERVICE_ICONS = {  # simple line icons for the six service cards
    "find": _SVG.format('<circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>'),
    "write": _SVG.format('<path d="M22 2 11 13"/><path d="M22 2 15 22l-4-9-9-4 20-7z"/>'),
    "operator": _SVG.format('<path d="M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.6A8 8 0 1 1 21 12z"/><path d="M8.5 12h.01M12 12h.01M15.5 12h.01"/>'),
    "smm": _SVG.format('<rect x="3" y="3" width="18" height="18" rx="5"/><circle cx="12" cy="12" r="4"/><path d="M17.5 6.5h.01"/>'),
    "crm": _SVG.format('<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 10h18M9 10v10"/>'),
    "research": _SVG.format('<path d="M3 3v18h18"/><path d="m7 15 4-4 3 3 6-6"/>'),
}

PACK_ICONS = {  # line icons for the industry templates (same style as the service icons)
    "cafe": _SVG.format('<path d="M4 9h13v5a5 5 0 0 1-5 5H9a5 5 0 0 1-5-5V9z"/><path d="M17 11h1.5a2.5 2.5 0 0 1 0 5H17"/><path d="M8 3v3M12 3v3"/>'),
    "realtor": _SVG.format('<path d="M3 11 12 4l9 7"/><path d="M5 10v10h14V10"/><path d="M10 20v-6h4v6"/>'),
    "education": _SVG.format('<path d="M2 9 12 4l10 5-10 5L2 9z"/><path d="M6 11v5c3 2.5 9 2.5 12 0v-5"/><path d="M22 9v6"/>'),
    "shop": _SVG.format('<path d="M5 8h14l-1 12H6L5 8z"/><path d="M9 8V6a3 3 0 0 1 6 0v2"/>'),
    "beauty": _SVG.format('<path d="M12 3l1.8 4.7L18 9l-4.2 1.3L12 15l-1.8-4.7L6 9l4.2-1.3L12 3z"/><path d="M18 15l.8 2.2L21 18l-2.2.8L18 21l-.8-2.2L15 18l2.2-.8L18 15z"/>'),
    "clinic": _SVG.format('<rect x="3" y="3" width="18" height="18" rx="5"/><path d="M12 8v8M8 12h8"/>'),
}

FALLBACK_QUESTIONS = [
    "Who are your customers, and in which city or country?",
    "Which languages do your customers write in?",
    "What tone should messages have (friendly, formal...)?",
]


def create_site(db_path: Path | None = None, files_root: Path | None = None, run_in_thread: bool = True,
                secret: bytes | None = None) -> FastAPI:
    app = FastAPI(title="Axon", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.db_path = db_path
    app.state.files_root = (files_root or BUSINESSES_DIR).resolve()
    app.state.run_in_thread = run_in_thread
    app.state.secret = secret
    templates = Jinja2Templates(directory=str(SITE_DIR / "templates"))
    templates.env.filters["fromjson"] = json.loads
    templates.env.filters["thousands"] = lambda n: f"{int(n):,}".replace(",", " ")
    app.mount("/static", StaticFiles(directory=str(SITE_DIR / "static")), name="static")

    if run_in_thread and os.getenv("TELEGRAM_POLLING", "1") != "0":
        @app.on_event("startup")
        def _start_telegram() -> None:  # one background loop answers every connected client bot
            app.state.tg_stop = telegram_bot.start_background(app.state.db_path)

    if run_in_thread and os.getenv("SCHEDULER", "1") != "0":
        @app.on_event("startup")
        def _start_scheduler() -> None:  # daily/weekly auto-runs at 09:00 and the 20:00 evening report
            app.state.sched_stop = scheduler.start_background(app.state.db_path)

    def content() -> dict[str, Any]:
        return yaml.safe_load((SITE_DIR / "content.yaml").read_text(encoding="utf-8"))

    def conn():
        return db.connect(app.state.db_path)

    @app.middleware("http")
    async def same_origin_only(request: Request, call_next):
        if request.method == "POST":
            origin = request.headers.get("origin") or request.headers.get("referer") or ""
            if origin and urlparse(origin).netloc != request.url.netloc:
                return Response("Cross-site request refused.", status_code=403)
        response = await call_next(request)
        chosen = request.query_params.get("lang")
        if chosen in i18n.LANGUAGES:  # remember the visitor's language choice
            response.set_cookie(i18n.COOKIE, chosen, max_age=365 * 86400, samesite="lax")
        return response

    def client_id(request: Request) -> int | None:
        return accounts.read_session(request.cookies.get(COOKIE), app.state.secret)

    def lang_of(request: Request) -> str:
        return i18n.pick_language(request.query_params.get("lang"), request.cookies.get(i18n.COOKIE),
                                  request.headers.get("accept-language"))

    def err(request: Request, key: str, **kw: Any) -> str:
        return str(i18n.texts(lang_of(request))["errors"][key]).format(**kw)

    def plan_name(request: Request, key: str) -> str:
        return i18n.texts(lang_of(request))["plans"][key]["name"]

    def page(request: Request, name: str, **ctx: Any):
        cid = client_id(request)
        lang = lang_of(request)
        ctx.setdefault("c", content())
        ctx["plans"] = billing.PLANS
        ctx["L"] = i18n.texts(lang)
        ctx["lang"] = lang
        ctx["atext"] = lambda key: ctx["L"]["agents"].get(key) or agent_library.agent_text(key, lang)
        ctx["cats"] = dict(agent_library.categories(lang))
        ctx["agent_total"] = len(agent_library.load_library())
        ctx.setdefault("packs", agent_library.load_packs(lang))
        ctx["pack_icons"] = PACK_ICONS
        ctx["languages"] = i18n.LANGUAGES
        ctx["path"] = request.url.path
        # cache-buster: changes whenever a static file is edited, so browsers fetch the new CSS/JS
        ctx["asset_v"] = int(max(p.stat().st_mtime for p in (SITE_DIR / "static").glob("*.*")))
        if cid:
            with_conn = conn()
            ctx["me"] = with_conn.execute("SELECT id, name, email, company FROM clients WHERE id = ?", (cid,)).fetchone()
            ctx["ent"] = billing.entitlement(with_conn, cid)
        return templates.TemplateResponse(request, name, ctx)

    def require_client(request: Request) -> int:
        cid = client_id(request)
        if cid is None:
            raise HTTPException(status_code=303, headers={"Location": "/login"})
        return cid

    def login_response(cid: int, to: str = "/app") -> RedirectResponse:
        r = RedirectResponse(to, status_code=303)
        r.set_cookie(COOKIE, accounts.make_session(cid, app.state.secret), httponly=True, samesite="lax",
                     secure=os.getenv("COOKIE_SECURE", "") == "1",
                     max_age=accounts.SESSION_DAYS * 86400)
        return r

    # ------------------------------------------------------------ public pages

    @app.get("/")
    def home(request: Request):
        small = {k: v.replace('width="22" height="22"', 'width="15" height="15"') for k, v in SERVICE_ICONS.items()}
        return page(request, "home.html", icons=SERVICE_ICONS, icons_small=small)

    @app.post("/setup-request")
    async def setup_request(request: Request):
        """Public order form for the "we set it up for you" service. Stored for the owner; never auto-replied."""
        f = await _form(request)
        name, contact = (f.get("name") or "").strip()[:80], (f.get("contact") or "").strip()[:80]
        if not name or len(re.sub(r"\D", "", contact)) < 7 and not contact.startswith("@"):
            return RedirectResponse("/?setup=invalid#setup", status_code=303)
        c = conn()
        c.execute("INSERT INTO setup_requests (name, contact, business, message, lang, created_at) VALUES (?,?,?,?,?,?)",
                  (name, contact, (f.get("business") or "").strip()[:120], (f.get("message") or "").strip()[:1000],
                   lang_of(request), db.now()))
        c.commit()
        db.log_action(c, "website", "setup_requested", {"name": name, "business": f.get("business", "")[:120]})
        try:  # alert the owner on Telegram if alerts are configured; the request is saved either way
            from .tools import telegram
            telegram.send(f"New setup request: {name} · {contact} · {f.get('business', '')[:60]}")
        except Exception:
            pass
        return RedirectResponse("/?setup=ok#setup", status_code=303)

    @app.get("/agents")
    def agents_catalog(request: Request):
        return page(request, "agents.html", library=agent_library.load_library())

    @app.get("/signup")
    def signup_form(request: Request, plan: str = "trial"):
        return page(request, "signup.html", form={}, error=None, chosen=plan)

    @app.post("/signup")
    async def signup(request: Request):
        f = await _form(request)
        c = conn()
        try:
            cid = accounts.create_client(c, f.get("name", ""), f.get("email", ""), f.get("company", ""), f.get("password", ""))
        except accounts.AccountError as e:
            message = err(request, e.code) if e.code else str(e)
            return page(request, "signup.html", form=f, error=message, chosen=f.get("plan", "trial"))
        billing.start_trial(c, cid)
        plan = f.get("plan", "trial")
        if plan in billing.PAID_PLANS:
            billing.choose_plan(c, cid, plan)
            return login_response(cid, "/app/billing")
        return login_response(cid, "/app/new")

    @app.get("/login")
    def login_form(request: Request):
        return page(request, "login.html", form={}, error=None)

    @app.post("/login")
    async def login(request: Request):
        f = await _form(request)
        cid = accounts.authenticate(conn(), f.get("email", ""), f.get("password", ""))
        if cid is None:
            return page(request, "login.html", form={"email": f.get("email", "")}, error=err(request, "wrong_login"))
        return login_response(cid)

    @app.post("/logout")
    def logout():
        r = RedirectResponse("/", status_code=303)
        r.delete_cookie(COOKIE)
        return r

    # ------------------------------------------------------------ client portal

    def my_businesses(c, cid: int):
        return c.execute("""SELECT b.*, (SELECT COUNT(*) FROM agents a WHERE a.business_id = b.id) AS agent_count
                            FROM businesses b WHERE b.client_id = ? ORDER BY b.id DESC""", (cid,)).fetchall()

    def my_business(c, cid: int, slug: str):
        b = c.execute("SELECT * FROM businesses WHERE slug = ? AND client_id = ?", (slug, cid)).fetchone()
        if b is None:
            raise HTTPException(404, "Business not found")
        return b

    @app.get("/app")
    def app_home(request: Request):
        cid = require_client(request)
        c = conn()
        billing.run_billing_cycle(c)
        pending = c.execute("""SELECT COUNT(*) FROM approvals ap JOIN runs r ON r.id = ap.run_id JOIN agents a ON a.id = r.agent_id
                               JOIN businesses b ON b.id = a.business_id WHERE b.client_id = ? AND ap.status = 'pending'""",
                            (cid,)).fetchone()[0]
        return page(request, "app_home.html", businesses=my_businesses(c, cid), pending=pending)

    @app.get("/app/new")
    def app_new(request: Request, need: str = ""):
        require_client(request)
        return page(request, "app_new.html", form={"description": need.strip()[:300]} if need.strip() else {}, error=None)

    def new_business_problem(request: Request, c, cid: int, name: str, need_text: tuple = ()) -> str | None:
        """Why this client may not create/update a business with this name (None = allowed).

        A name that already exists is allowed only when it is this client's own business: businesses of other
        clients and the owner's own businesses (no client) are never touched. A new business must fit the plan.
        """
        if not (name or "").strip() or any(not (t or "").strip() for t in need_text):
            return err(request, "fill_all")
        try:
            slug = intake.slugify(name)
        except ValueError:
            return err(request, "fill_all")
        row = c.execute("SELECT client_id FROM businesses WHERE slug = ?", (slug,)).fetchone()
        if row is not None and row["client_id"] != cid:
            return err(request, "name_taken")
        ent = billing.entitlement(c, cid)
        # Only a full active plan blocks a new business here; an unpaid plan is explained at the approve step.
        if row is None and ent["active"] and ent["businesses_left"] <= 0:
            return err(request, "no_room_business")
        return None

    @app.post("/app/new/pack")
    async def app_new_pack(request: Request):
        """Industry template: name + city in, a working team out. No prompts, no questions."""
        cid = require_client(request)
        f = await _form(request)
        c = conn()
        lang = lang_of(request)
        pack = next((p for p in agent_library.load_packs(lang) if p["key"] == f.get("pack")), None)
        name, city = (f.get("name") or "").strip(), (f.get("city") or "").strip()
        def back(error: str):
            return page(request, "app_new.html", form={}, error=error, packs=agent_library.load_packs(lang),
                        open_pack=f.get("pack"))
        if pack is None or not name:
            return back(err(request, "fill_all"))
        problem = new_business_problem(request, c, cid, name)
        if problem:
            return back(problem)
        ent = billing.entitlement(c, cid)
        if not ent["active"]:
            return back(err(request, "not_active"))
        city_txt = city or "Uzbekistan"
        profile = intake.save_business(c, name, pack["description"].format(city=city_txt), pack["request"],
                                       [{"question": "City", "answer": city_txt}], base_dir=app.state.files_root)
        c.execute("UPDATE businesses SET client_id = ? WHERE id = ? AND (client_id IS NULL OR client_id = ?)",
                  (cid, profile["id"], cid))
        c.commit()
        agents = agent_library.pack_agents(pack)
        for a in agents:
            a["doc_language"] = a["post_language"] = i18n.MODEL_LANGUAGE[lang]
        existing = {r[0] for r in c.execute("SELECT a.slug FROM agents a JOIN businesses b ON b.id = a.business_id "
                                            "WHERE b.slug = ?", (profile["slug"],))}
        room = max(0, ent["agents_left"])
        chosen = [a["slug"] for a in agents if a["slug"] in existing]
        chosen += [a["slug"] for a in agents if a["slug"] not in existing][:room]
        if not chosen:
            return back(err(request, "plan_limit", plan=plan_name(request, ent["plan"].key), n=0))
        designer.save_proposal(c, profile["slug"], agents, base_dir=app.state.files_root)
        designer.approve(c, profile["slug"], chosen, app.state.files_root)
        generator.generate(c, profile["slug"], app.state.files_root)
        db.log_action(c, "user", "pack_launched", {"business": profile["slug"], "pack": pack["key"], "agents": chosen})
        return RedirectResponse(f"/app/b/{profile['slug']}?pack={len(chosen)}-{len(agents)}", status_code=303)

    @app.post("/app/new")
    async def app_new_questions(request: Request):
        cid = require_client(request)
        f = await _form(request)
        c = conn()
        error = None
        error = new_business_problem(request, c, cid, f.get("name", ""), need_text=(f.get("description"), f.get("request")))
        if error:
            return page(request, "app_new.html", form=f, error=error)
        lang = lang_of(request)
        questions: list[str] = []
        local = get_settings().llm_provider == "ollama"
        if not (local and lang in i18n.USE_FIXED_QUESTIONS):  # local models write poor KK/UZ questions: use the translated set
            try:
                questions = await run_in_threadpool(intake.clarifying_questions, f["name"], f["description"],
                                                    f["request"], language=i18n.MODEL_LANGUAGE[lang])
            except llm.LLMError:
                questions = []
        fallback = i18n.texts(lang).get("fallback_questions") or FALLBACK_QUESTIONS
        return page(request, "app_questions.html", form=f, questions=questions or fallback)

    @app.post("/app/new/design")
    async def app_design(request: Request):
        cid = require_client(request)
        f = await _form(request, multi=True)
        one = {k: v[0] if v else "" for k, v in f.items()}
        clar = [{"question": q, "answer": a or "(no answer)"} for q, a in zip(f.get("question", []), f.get("answer", []))]
        c = conn()
        # Re-check here, not only on the first step: this endpoint can be called directly.
        problem = new_business_problem(request, c, cid, one.get("name", ""), need_text=(one.get("description"), one.get("request")))
        if problem:
            return page(request, "app_new.html", form=one, error=problem)
        profile = intake.save_business(c, one["name"], one["description"], one["request"], clar, base_dir=app.state.files_root)
        c.execute("UPDATE businesses SET client_id = ? WHERE id = ? AND (client_id IS NULL OR client_id = ?)",
                  (cid, profile["id"], cid))
        c.commit()
        lang = lang_of(request)
        model_kw: dict[str, Any] = {"num_predict": 400}
        if lang in i18n.MODEL_FOR_LANG:
            model_kw["model"] = i18n.MODEL_FOR_LANG[lang]
        agents = await run_in_threadpool(lambda: agent_library.propose(
            profile, one["request"], language=i18n.MODEL_LANGUAGE[lang], **model_kw))
        for a in agents:  # drafts come out in the language the client uses on the site
            a["doc_language"] = a["post_language"] = i18n.MODEL_LANGUAGE[lang]
        ent = billing.entitlement(c, cid)
        if ent["active"]:
            agent_library.limit_recommended(agents, ent["agents_left"])
        designer.save_proposal(c, profile["slug"], agents, base_dir=app.state.files_root)
        return page(request, "app_review.html", slug=profile["slug"], business_name=one["name"], agents=agents, error=None)

    @app.post("/app/new/{slug}/approve")
    async def app_approve(request: Request, slug: str):
        cid = require_client(request)
        c = conn()
        my_business(c, cid, slug)
        chosen = (await _form(request, multi=True)).get("agent", [])
        agents = designer.load_proposal(slug, app.state.files_root)
        ent = billing.entitlement(c, cid)
        existing = {r[0] for r in c.execute("SELECT a.slug FROM agents a JOIN businesses b ON b.id = a.business_id "
                                            "WHERE b.slug = ?", (slug,))}
        new = [s for s in chosen if s not in existing]
        error = None
        if not chosen:
            error = err(request, "tick_one")
        elif not ent["active"]:
            error = err(request, "not_active")
        elif len(new) > ent["agents_left"]:
            error = err(request, "plan_limit", plan=plan_name(request, ent["plan"].key), n=ent["agents_left"])
        if error:
            return page(request, "app_review.html", slug=slug, business_name=slug, agents=agents, error=error, chosen=chosen)
        designer.approve(c, slug, chosen, app.state.files_root)
        generator.generate(c, slug, app.state.files_root)
        return RedirectResponse(f"/app/b/{slug}", status_code=303)

    @app.get("/app/b/{slug}")
    def app_business(request: Request, slug: str):
        cid = require_client(request)
        c = conn()
        b = my_business(c, cid, slug)
        agents = c.execute("""SELECT a.*, r.id AS run_id, r.status AS run_status, r.summary AS run_summary
                              FROM agents a LEFT JOIN runs r ON r.id = (SELECT MAX(id) FROM runs WHERE agent_id = a.id)
                              WHERE a.business_id = ? ORDER BY a.id""", (b["id"],)).fetchall()
        drafts = c.execute("""SELECT ap.*, a.name AS agent_name, a.slug AS agent_slug FROM approvals ap JOIN runs r ON r.id = ap.run_id
                              JOIN agents a ON a.id = r.agent_id WHERE a.business_id = ? AND ap.status = 'pending'
                              ORDER BY ap.id DESC LIMIT 50""", (b["id"],)).fetchall()
        files = c.execute("""SELECT o.* FROM outputs o JOIN runs r ON r.id = o.run_id JOIN agents a ON a.id = r.agent_id
                             WHERE a.business_id = ? AND o.kind != 'draft' ORDER BY o.id DESC LIMIT 30""", (b["id"],)).fetchall()
        busy = any(a["status"] in ("starting", "running", "stopping") for a in agents)
        tg = telegram_bot.bot_for(c, b["id"])
        tg_stats = c.execute("SELECT status, COUNT(*) FROM tg_drafts WHERE business_id = ? GROUP BY status", (b["id"],)).fetchall()
        return page(request, "app_business.html", b=b, agents=agents, drafts=drafts, files=files, auto_refresh=busy,
                    tg=tg, tg_stats={r[0]: r[1] for r in tg_stats}, tg_error=request.query_params.get("tg_error", ""),
                    kn=knowledge.get(c, b["id"]), kn_msg=request.query_params.get("kn", ""),
                    auto=scheduler.settings(c, b["id"]), auto_msg=request.query_params.get("auto", ""),
                    plan_info=_schedule_info(agents))

    @app.post("/app/b/{slug}/automation")
    async def app_automation(request: Request, slug: str):
        cid = require_client(request)
        c = conn()
        b = my_business(c, cid, slug)
        f = await _form(request)
        scheduler.save_settings(c, b["id"], autorun=f.get("autorun") == "1", report=f.get("report") == "1")
        return RedirectResponse(f"/app/b/{slug}?auto=ok#automation", status_code=303)

    @app.post("/app/b/{slug}/knowledge")
    async def app_knowledge_save(request: Request, slug: str):
        cid = require_client(request)
        c = conn()
        b = my_business(c, cid, slug)
        form = await request.form()
        data = {f: form.get(f, "") for f in knowledge.FIELDS}
        upload = form.get("file")
        if upload is not None and getattr(upload, "filename", ""):
            raw = await upload.read()
            if len(raw) > 2_000_000:
                return RedirectResponse(f"/app/b/{slug}?kn=big#knowledge", status_code=303)
            try:
                extracted = knowledge.extract_file(upload.filename, raw)
            except Exception:
                return RedirectResponse(f"/app/b/{slug}?kn=type#knowledge", status_code=303)
            target = form.get("file_to", "prices") if form.get("file_to") in knowledge.FIELDS else "prices"
            data[target] = (str(data[target]).strip() + "\n" + extracted).strip()
        knowledge.save(c, b["id"], data)
        return RedirectResponse(f"/app/b/{slug}?kn=ok#knowledge", status_code=303)

    @app.post("/app/b/{slug}/telegram")
    async def app_telegram_connect(request: Request, slug: str):
        cid = require_client(request)
        c = conn()
        b = my_business(c, cid, slug)
        token = (await _form(request)).get("token", "")
        try:
            lang = lang_of(request)  # the token check calls Telegram, so it runs in a worker thread with its own connection
            await run_in_threadpool(lambda: telegram_bot.connect(db.connect(app.state.db_path), b["id"], token, lang))
        except telegram_bot.TelegramError:
            return RedirectResponse(f"/app/b/{slug}?tg_error=1#telegram", status_code=303)
        return RedirectResponse(f"/app/b/{slug}#telegram", status_code=303)

    @app.post("/app/b/{slug}/telegram/disconnect")
    def app_telegram_disconnect(request: Request, slug: str):
        cid = require_client(request)
        c = conn()
        telegram_bot.disconnect(c, my_business(c, cid, slug)["id"])
        return RedirectResponse(f"/app/b/{slug}#telegram", status_code=303)

    def my_agent(c, cid: int, agent_id: int):
        a = c.execute("""SELECT a.*, b.slug AS business_slug FROM agents a JOIN businesses b ON b.id = a.business_id
                         WHERE a.id = ? AND b.client_id = ?""", (agent_id, cid)).fetchone()
        if a is None:
            raise HTTPException(404, "Agent not found")
        return a

    @app.post("/app/agents/{agent_id}/start")
    def app_start(request: Request, agent_id: int):
        cid = require_client(request)
        c = conn()
        a = my_agent(c, cid, agent_id)
        if not billing.entitlement(c, cid)["active"]:
            raise HTTPException(402, "Your subscription isn't active. Choose a plan in Billing.")
        if not c.execute("UPDATE agents SET status = 'starting' WHERE id = ? AND status = 'stopped'", (agent_id,)).rowcount:
            raise HTTPException(409, "This agent is already running.")
        c.commit()
        db.log_action(c, f"client:{cid}", "agent_start_clicked", {"agent_id": agent_id})
        _launch(app, Path(a["config_path"]))
        return RedirectResponse(f"/app/b/{a['business_slug']}", status_code=303)

    @app.post("/app/agents/{agent_id}/stop")
    def app_stop(request: Request, agent_id: int):
        cid = require_client(request)
        c = conn()
        a = my_agent(c, cid, agent_id)
        runner.request_stop(c, agent_id)
        return RedirectResponse(f"/app/b/{a['business_slug']}", status_code=303)

    @app.post("/app/drafts/{approval_id}/{decision}")
    def app_decide(request: Request, approval_id: int, decision: str):
        cid = require_client(request)
        if decision not in ("approve", "reject"):
            raise HTTPException(404)
        c = conn()
        row = c.execute("""SELECT b.slug FROM approvals ap JOIN runs r ON r.id = ap.run_id JOIN agents a ON a.id = r.agent_id
                           JOIN businesses b ON b.id = a.business_id WHERE ap.id = ? AND b.client_id = ?""",
                        (approval_id, cid)).fetchone()
        if row is None:
            raise HTTPException(404, "Draft not found")
        db.decide_approval(c, approval_id, approved=decision == "approve")
        return RedirectResponse(f"/app/b/{row['slug']}#drafts", status_code=303)

    @app.get("/app/files/{output_id}")
    def app_file(request: Request, output_id: int):
        cid = require_client(request)
        row = conn().execute("""SELECT o.path FROM outputs o JOIN runs r ON r.id = o.run_id JOIN agents a ON a.id = r.agent_id
                                JOIN businesses b ON b.id = a.business_id WHERE o.id = ? AND b.client_id = ?""",
                             (output_id, cid)).fetchone()
        if row is None:
            raise HTTPException(404, "File not found")
        path = Path(row["path"]).resolve()
        if not path.is_relative_to(app.state.files_root) or not path.is_file():
            raise HTTPException(404, "File not available")
        return FileResponse(path, filename=path.name)

    @app.get("/app/billing")
    def app_billing(request: Request, paid: int = 0):
        cid = require_client(request)
        c = conn()
        billing.run_billing_cycle(c)
        invoices = c.execute("SELECT * FROM invoices WHERE client_id = ? ORDER BY id DESC", (cid,)).fetchall()
        pays = c.execute("SELECT * FROM payments WHERE client_id = ? ORDER BY id DESC", (cid,)).fetchall()
        sub = billing.current_subscription(c, cid)
        open_ids = [inv["id"] for inv in invoices if inv["status"] == "unpaid"]
        uzs = {i: payments.invoice_uzs(c, i) for i in open_ids}
        kzt = {i: payments.invoice_local(c, i, "KZT") for i in open_ids}
        return page(request, "app_billing.html", invoices=invoices, payments=pays, sub=sub, paid=paid,
                    providers=payments.providers(), uzs=uzs, kzt=kzt)

    @app.get("/app/billing/go/{invoice_id}/{provider}")
    def app_pay_provider(request: Request, invoice_id: int, provider: str):
        """Send the client to Click's or Payme's own payment page. The invoice turns paid only on their callback."""
        cid = require_client(request)
        c = conn()
        inv = c.execute("SELECT id, status FROM invoices WHERE id = ? AND client_id = ?", (invoice_id, cid)).fetchone()
        if inv is None or inv["status"] != "unpaid":
            raise HTTPException(404, "Invoice not found")
        uzs = payments.invoice_uzs(c, invoice_id)
        if provider not in ("click", "payme") or provider not in payments.providers() or not uzs:
            raise HTTPException(400, "This payment method is not available")
        back = str(request.base_url).rstrip("/") + "/app/billing?back=1"
        url = (payments.click_url if provider == "click" else payments.payme_url)(invoice_id, uzs, back)
        return RedirectResponse(url, status_code=303)

    @app.post("/pay/payme")
    async def payme_callback(request: Request):
        try:
            body = json.loads(await request.body())
        except ValueError:
            body = None
        return payments.payme_rpc(conn(), body, request.headers.get("authorization"))

    @app.post("/pay/click/{stage}")
    async def click_callback(request: Request, stage: str):
        if stage not in ("prepare", "complete"):
            raise HTTPException(404)
        return payments.click_handle(conn(), await _form(request), stage)

    @app.post("/pay/uzum/{op}")
    async def uzum_callback(request: Request, op: str):
        try:
            body = json.loads(await request.body())
        except ValueError:
            body = None
        return payments.uzum_handle(conn(), op, body, request.headers.get("authorization"))

    @app.get("/pay/kaspi")
    def kaspi_callback(request: Request):
        if not payments.kaspi_ip_ok(request.client.host if request.client else None, request.headers):
            raise HTTPException(403, "Forbidden")
        return payments.kaspi_handle(conn(), dict(request.query_params))

    @app.post("/app/billing/plan")
    async def app_choose_plan(request: Request):
        cid = require_client(request)
        plan = (await _form(request)).get("plan", "")
        try:
            billing.choose_plan(conn(), cid, plan)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return RedirectResponse("/app/billing", status_code=303)

    @app.post("/app/billing/pay/{invoice_id}")
    def app_pay_test(request: Request, invoice_id: int):
        """TEST MODE payment: no money moves. Replace with a real provider (Payme, Click, Stripe) later."""
        cid = require_client(request)
        c = conn()
        inv = c.execute("SELECT id FROM invoices WHERE id = ? AND client_id = ?", (invoice_id, cid)).fetchone()
        if inv is None:
            raise HTTPException(404, "Invoice not found")
        try:
            billing.record_payment(c, invoice_id, "test", reference="TEST MODE", recorded_by=f"client:{cid}")
        except ValueError as e:
            raise HTTPException(400, str(e))
        return RedirectResponse("/app/billing?paid=1", status_code=303)

    return app


async def _form(request: Request, multi: bool = False) -> dict:
    data = parse_qs((await request.body()).decode("utf-8"), keep_blank_values=True)
    if multi:
        return {k: [v.strip() for v in vals] for k, vals in data.items()}
    return {k: vals[0].strip() for k, vals in data.items()}


def _schedule_info(agents) -> dict[int, dict[str, str]]:
    """Per agent: its schedule and the next automatic run (local time, dd.mm hh:mm)."""
    from datetime import datetime, timezone
    now_local = datetime.now(timezone.utc).astimezone(scheduler.LOCAL)
    out = {}
    for a in agents:
        sched = scheduler.schedule_of(a["config_path"])
        nxt = scheduler.next_run(sched, now_local)
        out[a["id"]] = {"schedule": sched, "next": nxt.strftime("%d.%m %H:%M") if nxt else ""}
    return out


def _launch(app: FastAPI, config_path: Path) -> None:
    def work():
        c = db.connect(app.state.db_path)
        try:
            runner.run_agent(config_path, conn=c)
        except Exception as e:  # the run record keeps the details
            db.log_action(c, "site", "run_error", {"config": str(config_path), "error": str(e)[:300]})
        finally:
            c.execute("UPDATE agents SET status = 'stopped' WHERE config_path = ? AND status = 'starting'", (str(config_path),))
            c.commit()
            c.close()

    if app.state.run_in_thread:
        threading.Thread(target=work, daemon=True).start()
    else:
        work()


def main() -> None:
    import uvicorn

    from .main import port_in_use

    port = int(os.getenv("PORT", "8080"))
    if port_in_use(port):
        print(f"Something is already running on port {port}. Open http://127.0.0.1:{port} or stop the other window first.")
        raise SystemExit(1)
    print(f"Axon website: http://127.0.0.1:{port}  (Ctrl+C to stop)")
    # On a server (Docker) set HOST=0.0.0.0 behind the HTTPS proxy; locally it stays private to this computer.
    uvicorn.run(create_site(), host=os.getenv("HOST", "127.0.0.1"), port=port, proxy_headers=True, forwarded_allow_ips="*")


if __name__ == "__main__":
    main()
