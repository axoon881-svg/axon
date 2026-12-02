"""Dashboard: businesses, agents, runs, outputs, approvals and the action log.

    .\\.venv\\Scripts\\python.exe -m factory.main      ->  http://127.0.0.1:8000

Only reachable from this laptop (127.0.0.1). Buttons that change something are POST requests,
and requests coming from other websites are refused.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool

from . import billing, db, designer, generator, intake, llm, network, runner, xray
from .config import BUSINESSES_DIR, PROJECT_ROOT, get_settings

DASHBOARD_DIR = PROJECT_ROOT / "dashboard"
templates = Jinja2Templates(directory=str(DASHBOARD_DIR / "templates"))
templates.env.filters["fromjson"] = json.loads


def create_app(db_path: Path | None = None, files_root: Path | None = None, run_in_thread: bool = True) -> FastAPI:
    app = FastAPI(title="Agent Factory", docs_url=None, redoc_url=None)
    app.state.db_path = db_path
    app.state.files_root = (files_root or BUSINESSES_DIR).resolve()
    app.state.run_in_thread = run_in_thread
    app.mount("/static", StaticFiles(directory=str(DASHBOARD_DIR / "static")), name="static")

    # Clear leftovers from a crash: runs marked "running" that have been silent for a while.
    # (Runs started from PowerShell keep logging steps, so they are left alone.)
    with _conn(app) as conn:
        cleanup_stale_runs(conn)

    @app.middleware("http")
    async def same_origin_only(request: Request, call_next):
        if request.method == "POST":
            origin = request.headers.get("origin") or request.headers.get("referer") or ""
            if origin and urlparse(origin).netloc != request.url.netloc:
                return Response("Cross-site request refused.", status_code=403)
        return await call_next(request)

    def page(request: Request, name: str, **ctx: Any):
        with _conn(app) as conn:
            ctx["pending_count"] = conn.execute("SELECT COUNT(*) FROM approvals WHERE status = 'pending'").fetchone()[0]
        s = get_settings()
        ctx["provider_label"] = f"Local · {s.ollama_model}" if s.llm_provider == "ollama" else f"Claude · {s.default_model}"
        return templates.TemplateResponse(request, name, ctx)

    @app.get("/")
    def index(request: Request):
        with _conn(app) as conn:
            businesses = conn.execute("""
                SELECT b.*, COUNT(a.id) AS agent_count,
                       SUM(a.status IN ('starting', 'running')) AS running_count
                FROM businesses b LEFT JOIN agents a ON a.business_id = b.id
                GROUP BY b.id ORDER BY b.name""").fetchall()
            runs = _recent_runs(conn, limit=10)
            stats = {
                "businesses": len(businesses),
                "agents": conn.execute("SELECT COUNT(*) FROM agents").fetchone()[0],
                "runs_done": conn.execute("SELECT COUNT(*) FROM runs WHERE status = 'done'").fetchone()[0],
                "files": conn.execute("SELECT COUNT(*) FROM outputs").fetchone()[0],
            }
        return page(request, "index.html", businesses=businesses, runs=runs, stats=stats)

    @app.get("/business/{slug}")
    def business(request: Request, slug: str):
        with _conn(app) as conn:
            biz = conn.execute("SELECT * FROM businesses WHERE slug = ?", (slug,)).fetchone()
            if biz is None:
                raise HTTPException(404, "Business not found")
            agents = conn.execute("""
                SELECT a.*, r.id AS last_run_id, r.status AS last_status, r.started_at AS last_started,
                       r.finished_at AS last_finished
                FROM agents a
                LEFT JOIN runs r ON r.id = (SELECT MAX(id) FROM runs WHERE agent_id = a.id)
                WHERE a.business_id = ? ORDER BY a.id""", (biz["id"],)).fetchall()
            runs = _recent_runs(conn, business_id=biz["id"], limit=20)
            last_xray = xray.latest(conn, biz["id"])
        any_running = any(a["status"] in ("starting", "running", "stopping") for a in agents)
        details = {}
        for a in agents:
            try:
                cfg = runner.load_config(Path(a["config_path"]))
                details[a["id"]] = {"tools": cfg.get("tools", []), "schedule": cfg.get("schedule", "manual")}
            except Exception:  # a broken agent.yaml must not break the page
                details[a["id"]] = {"tools": [], "schedule": "manual"}
        net = network.profile(slug, app.state.files_root)
        return page(request, "business.html", biz=biz, agents=agents, runs=runs, auto_refresh=any_running,
                    details=details, xray=last_xray, xray_headline=_xray_headline(last_xray), net=net)

    # ---------- Money X-Ray: what slow or missing replies cost, and the one-click fix ----------

    @app.post("/business/{slug}/xray")
    def xray_run(slug: str):
        with _conn(app) as conn:
            if conn.execute("SELECT 1 FROM businesses WHERE slug = ?", (slug,)).fetchone() is None:
                raise HTTPException(404, "Business not found")
            xray.run(conn, slug, app.state.files_root)
        return RedirectResponse(f"/business/{slug}/xray", status_code=303)

    @app.get("/business/{slug}/xray")
    def xray_page(request: Request, slug: str, added: str = ""):
        with _conn(app) as conn:
            biz = conn.execute("SELECT * FROM businesses WHERE slug = ?", (slug,)).fetchone()
            if biz is None:
                raise HTTPException(404, "Business not found")
            rep = xray.latest(conn, biz["id"])
            team = {r["slug"] for r in conn.execute("SELECT slug FROM agents WHERE business_id = ?", (biz["id"],))}
        fix = [f for f in (rep or {}).get("findings", []) if f["fix"] != "knowledge"]
        return page(request, "xray.html", biz=biz, rep=rep, headline=_xray_headline(rep),
                    can_fix=bool(fix) and "ai-operator" not in team, added=added)

    @app.post("/business/{slug}/xray/fix")
    def xray_fix(slug: str):
        with _conn(app) as conn:
            if conn.execute("SELECT 1 FROM businesses WHERE slug = ?", (slug,)).fetchone() is None:
                raise HTTPException(404, "Business not found")
            try:
                added = xray.apply_fix(conn, slug, app.state.files_root)
            except ValueError as e:
                raise HTTPException(400, str(e))
        return RedirectResponse(f"/business/{slug}/xray?added={quote(','.join(added))}", status_code=303)

    # ---------- Axon Network: businesses send each other customers ----------

    @app.get("/network")
    def network_page(request: Request, error: str = ""):
        with _conn(app) as conn:
            mem = network.members(conn, app.state.files_root)
            refs = network.referrals(conn)
            bal = network.balances(conn)
        return page(request, "network.html", members=mem, refs=refs, balances=bal, error=error)

    @app.post("/network/scan/{slug}")
    def network_scan(slug: str):
        with _conn(app) as conn:
            try:
                network.scan(conn, slug, app.state.files_root)
            except ValueError as e:
                return RedirectResponse(f"/network?error={quote(str(e))}", status_code=303)
        return RedirectResponse("/network", status_code=303)

    @app.post("/network/referrals/{ref_id}/close")
    async def network_close(request: Request, ref_id: int):
        form = await _read_form(request)
        try:
            amount = None if form.get("outcome") == "lost" else float(form.get("amount", "0").replace(",", ".") or 0)
            with _conn(app) as conn:
                network.close(conn, ref_id, amount)
        except ValueError as e:
            return RedirectResponse(f"/network?error={quote(str(e))}", status_code=303)
        return RedirectResponse("/network", status_code=303)

    @app.post("/agents/{agent_id}/start")
    def start_agent(agent_id: int):
        with _conn(app) as conn:
            agent = conn.execute(
                "SELECT a.*, b.slug AS business_slug FROM agents a JOIN businesses b ON b.id = a.business_id "
                "WHERE a.id = ?", (agent_id,)).fetchone()
            if agent is None:
                raise HTTPException(404, "Agent not found")
            # Claim the agent in one atomic step, so a double-click can't start two runs.
            claimed = conn.execute(
                "UPDATE agents SET status = 'starting' WHERE id = ? AND status = 'stopped'", (agent_id,)).rowcount
            conn.commit()
            if not claimed:
                raise HTTPException(409, "Agent is already running.")
            db.log_action(conn, "user", "agent_start_clicked", {"agent_id": agent_id})
        _launch(app, Path(agent["config_path"]))
        return RedirectResponse(f"/business/{agent['business_slug']}", status_code=303)

    @app.post("/agents/{agent_id}/stop")
    def stop_agent(agent_id: int):
        with _conn(app) as conn:
            agent = conn.execute(
                "SELECT b.slug FROM agents a JOIN businesses b ON b.id = a.business_id WHERE a.id = ?",
                (agent_id,)).fetchone()
            if agent is None:
                raise HTTPException(404, "Agent not found")
            runner.request_stop(conn, agent_id)
        return RedirectResponse(f"/business/{agent['slug']}", status_code=303)

    @app.get("/runs/{run_id}")
    def run_detail(request: Request, run_id: int):
        with _conn(app) as conn:
            run = conn.execute("""
                SELECT r.*, a.name AS agent_name, a.slug AS agent_slug, b.name AS business_name, b.slug AS business_slug
                FROM runs r JOIN agents a ON a.id = r.agent_id JOIN businesses b ON b.id = a.business_id
                WHERE r.id = ?""", (run_id,)).fetchone()
            if run is None:
                raise HTTPException(404, "Run not found")
            outputs = conn.execute("SELECT * FROM outputs WHERE run_id = ? ORDER BY id", (run_id,)).fetchall()
            approvals = conn.execute("SELECT * FROM approvals WHERE run_id = ? ORDER BY id", (run_id,)).fetchall()
            steps = conn.execute(
                "SELECT * FROM action_log WHERE json_extract(detail, '$.run_id') = ? ORDER BY id", (run_id,)).fetchall()
        return page(request, "run.html", run=run, outputs=outputs, approvals=approvals, steps=steps,
                    auto_refresh=run["status"] == "running")

    @app.get("/outputs/{output_id}")
    def download_output(output_id: int):
        with _conn(app) as conn:
            row = conn.execute("SELECT path FROM outputs WHERE id = ?", (output_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "Output not found")
        path = Path(row["path"]).resolve()
        if not path.is_relative_to(app.state.files_root) or not path.is_file():
            raise HTTPException(404, "File not available")
        return FileResponse(path, filename=path.name)

    @app.get("/approvals")
    def approvals(request: Request, show: str = "pending"):
        with _conn(app) as conn:
            where = "WHERE ap.status = 'pending'" if show == "pending" else ""
            rows = conn.execute(f"""
                SELECT ap.*, a.name AS agent_name, b.name AS business_name
                FROM approvals ap
                LEFT JOIN runs r ON r.id = ap.run_id
                LEFT JOIN agents a ON a.id = r.agent_id
                LEFT JOIN businesses b ON b.id = a.business_id
                {where} ORDER BY ap.id DESC LIMIT 200""").fetchall()
        return page(request, "approvals.html", approvals=rows, show=show)

    @app.post("/approvals/{approval_id}/{decision}")
    def decide(approval_id: int, decision: str):
        if decision not in ("approve", "reject"):
            raise HTTPException(404)
        with _conn(app) as conn:
            if conn.execute("SELECT 1 FROM approvals WHERE id = ?", (approval_id,)).fetchone() is None:
                raise HTTPException(404, "Approval not found")
            db.decide_approval(conn, approval_id, approved=decision == "approve")
        return RedirectResponse("/approvals", status_code=303)

    # ---------- New business: describe -> questions -> proposed agents -> approve -> generated ----------

    @app.get("/new")
    def new_business(request: Request):
        return page(request, "new.html", form={}, error=None)

    @app.post("/new")
    async def new_business_questions(request: Request):
        form = await _read_form(request)
        name, description, goals = form.get("name", ""), form.get("description", ""), form.get("goals", "")
        if not (name and description):
            return page(request, "new.html", form=form, error="Please fill in at least the name and what the business does.")
        try:
            intake.slugify(name)
            questions = await run_in_threadpool(intake.clarifying_questions, name, description, goals)
        except (ValueError, llm.LLMError) as e:
            return page(request, "new.html", form=form, error=str(e))
        return page(request, "new_questions.html", form=form, questions=questions, error=None)

    @app.post("/new/design")
    async def new_business_design(request: Request):
        form = await _read_form(request, multi=True)
        one = {k: v[0] if v else "" for k, v in form.items()}
        questions, answers = form.get("question", []), form.get("answer", [])
        clar = [{"question": q, "answer": (a.strip() or "(no answer)")} for q, a in zip(questions, answers)]
        try:
            with _conn(app) as conn:
                profile = intake.save_business(conn, one["name"], one["description"], one.get("goals", ""), clar,
                                               base_dir=app.state.files_root)
            agents = await run_in_threadpool(designer.propose_agents, profile)
            with _conn(app) as conn:
                designer.save_proposal(conn, profile["slug"], agents, base_dir=app.state.files_root)
        except (ValueError, KeyError, llm.LLMError) as e:
            return page(request, "new_questions.html", form=one, questions=questions, error=str(e))
        return page(request, "new_review.html", slug=profile["slug"], business_name=one["name"], agents=agents, error=None)

    @app.post("/new/{slug}/approve")
    async def new_business_approve(request: Request, slug: str):
        form = await _read_form(request, multi=True)
        chosen = form.get("agent", [])
        with _conn(app) as conn:
            if not chosen:
                agents = designer.load_proposal(slug, app.state.files_root)
                name = conn.execute("SELECT name FROM businesses WHERE slug = ?", (slug,)).fetchone()
                return page(request, "new_review.html", slug=slug, business_name=name["name"] if name else slug, agents=agents,
                            error="Tick at least one agent to approve.")
            designer.approve(conn, slug, chosen, app.state.files_root)
            generator.generate(conn, slug, app.state.files_root)
        return RedirectResponse(f"/business/{slug}", status_code=303)

    # ---------- Finance: who paid, who owes, what you owe ----------

    @app.get("/setup-requests")
    def setup_requests(request: Request):
        with _conn(app) as conn:
            rows = conn.execute("SELECT * FROM setup_requests ORDER BY (status = 'done'), id DESC").fetchall()
        return page(request, "setup_requests.html", rows=rows)

    @app.post("/setup-requests/{req_id}/status")
    async def setup_request_status(req_id: int, request: Request):
        status = (await _read_form(request)).get("status", "new")
        if status in ("new", "contacted", "done"):
            with _conn(app) as conn:
                conn.execute("UPDATE setup_requests SET status = ? WHERE id = ?", (status, req_id))
                conn.commit()
        return RedirectResponse("/setup-requests", status_code=303)

    @app.get("/finance")
    def finance(request: Request, error: str = ""):
        with _conn(app) as conn:
            billing.run_billing_cycle(conn)
            s = billing.summary(conn)
        return page(request, "finance.html", s=s, error=error)

    @app.post("/finance/invoices/{invoice_id}/paid")
    async def finance_mark_paid(request: Request, invoice_id: int):
        form = await _read_form(request)
        try:
            with _conn(app) as conn:
                billing.record_payment(conn, invoice_id, form.get("method", "bank_transfer"),
                                       form.get("reference", ""), recorded_by="owner")
        except ValueError as e:
            return RedirectResponse(f"/finance?error={quote(str(e))}", status_code=303)
        return RedirectResponse("/finance", status_code=303)

    @app.post("/finance/payables")
    async def finance_add_payable(request: Request):
        form = await _read_form(request)
        try:
            amount = float(form.get("amount", "0").replace(",", "."))
            with _conn(app) as conn:
                billing.add_payable(conn, form.get("vendor", ""), amount, form.get("due_at", "") or db.now()[:10],
                                    form.get("description", ""))
        except ValueError as e:
            return RedirectResponse(f"/finance?error={quote(str(e))}", status_code=303)
        return RedirectResponse("/finance#payables", status_code=303)

    @app.post("/finance/payables/{payable_id}/pay")
    def finance_pay_payable(payable_id: int):
        try:
            with _conn(app) as conn:
                billing.pay_payable(conn, payable_id)
        except ValueError as e:
            return RedirectResponse(f"/finance?error={quote(str(e))}", status_code=303)
        return RedirectResponse("/finance#payables", status_code=303)

    @app.get("/log")
    def log(request: Request):
        with _conn(app) as conn:
            rows = conn.execute("SELECT * FROM action_log ORDER BY id DESC LIMIT 300").fetchall()
        return page(request, "log.html", rows=rows)

    return app


def _xray_headline(data: dict | None) -> str:
    if not data:
        return ""
    return xray.headline(xray.Report(**{k: v for k, v in data.items() if k in xray.Report.__dataclass_fields__}))


STALE_AFTER_MINUTES = 15


def cleanup_stale_runs(conn: sqlite3.Connection, stale_after_minutes: int = STALE_AFTER_MINUTES) -> int:
    from datetime import datetime, timedelta, timezone

    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=stale_after_minutes)).isoformat(timespec="seconds")
    stale = conn.execute("""
        SELECT r.id, r.agent_id FROM runs r
        WHERE r.status = 'running' AND COALESCE(
            (SELECT MAX(ts) FROM action_log WHERE json_extract(detail, '$.run_id') = r.id), r.started_at) < ?""",
        (cutoff,)).fetchall()
    for row in stale:
        conn.execute("UPDATE runs SET status = 'failed', summary = 'Interrupted (no activity; the process stopped).', "
                     "finished_at = ? WHERE id = ?", (db.now(), row["id"]))
        conn.execute("UPDATE agents SET status = 'stopped' WHERE id = ?", (row["agent_id"],))
    # Agents claimed by a dashboard click that never started a run.
    conn.execute("""UPDATE agents SET status = 'stopped' WHERE status IN ('starting', 'stopping', 'running')
                    AND id NOT IN (SELECT agent_id FROM runs WHERE status = 'running')""")
    conn.commit()
    return len(stale)


class _conn:
    """`with _conn(app) as conn:` opens a short-lived connection per request."""

    def __init__(self, app: FastAPI):
        self.path = app.state.db_path

    def __enter__(self) -> sqlite3.Connection:
        self.c = db.connect(self.path)
        return self.c

    def __exit__(self, *exc):
        self.c.close()


async def _read_form(request: Request, multi: bool = False) -> dict:
    """Parse a normal HTML form post (no extra packages needed)."""
    data = parse_qs((await request.body()).decode("utf-8"), keep_blank_values=True)
    if multi:
        return {k: [v.strip() for v in vals] for k, vals in data.items()}
    return {k: vals[0].strip() for k, vals in data.items()}


def _recent_runs(conn: sqlite3.Connection, business_id: int | None = None, limit: int = 20):
    where = "WHERE a.business_id = ?" if business_id else ""
    args = (business_id, limit) if business_id else (limit,)
    return conn.execute(f"""
        SELECT r.*, a.name AS agent_name, b.slug AS business_slug,
               (SELECT COUNT(*) FROM outputs o WHERE o.run_id = r.id) AS output_count,
               (SELECT COUNT(*) FROM approvals ap WHERE ap.run_id = r.id AND ap.status = 'pending') AS pending
        FROM runs r JOIN agents a ON a.id = r.agent_id JOIN businesses b ON b.id = a.business_id
        {where} ORDER BY r.id DESC LIMIT ?""", args).fetchall()


def _launch(app: FastAPI, config_path: Path) -> None:
    def work():
        conn = db.connect(app.state.db_path)
        try:
            runner.run_agent(config_path, conn=conn)
        except Exception as e:  # the run record already holds the details
            db.log_action(conn, "dashboard", "run_error", {"config": str(config_path), "error": str(e)[:300]})
        finally:
            # If the run never got going (e.g. bad config), release the claim.
            conn.execute("UPDATE agents SET status = 'stopped' WHERE config_path = ? AND status = 'starting'",
                         (str(config_path),))
            conn.commit()
            conn.close()

    if app.state.run_in_thread:
        threading.Thread(target=work, daemon=True).start()
    else:
        work()


def port_in_use(port: int, host: str = "127.0.0.1") -> bool:
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        return s.connect_ex((host, port)) == 0


def main() -> None:
    import uvicorn

    if port_in_use(8000):
        print("The dashboard (or another program) is already running on port 8000.\n"
              "- To use it: open http://127.0.0.1:8000\n"
              "- To restart it: find the other PowerShell window running it, press Ctrl+C there, then run this again.")
        raise SystemExit(1)
    print("Agent Factory dashboard: http://127.0.0.1:8000  (Ctrl+C to stop)")
    # The owner dashboard has no login: never publish it. On a server reach it through an SSH tunnel.
    import os
    uvicorn.run(create_app(), host=os.getenv("DASHBOARD_HOST", "127.0.0.1"), port=8000)


if __name__ == "__main__":
    main()
