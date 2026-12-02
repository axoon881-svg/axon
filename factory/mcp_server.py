"""Agent Factory as an MCP server (stdio), so Claude or any MCP client can use the factory.

    .\\.venv\\Scripts\\python.exe -m factory.mcp_server

Tools: see the status, list businesses and agents, read leads/reports/drafts, start and stop agents.
On purpose there is NO tool to approve, reject or send anything: approvals stay a human click in the
dashboard (http://127.0.0.1:8000/approvals).
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from mcp.server.mcpserver import MCPServer

from . import db
from .config import BUSINESSES_DIR, PROJECT_ROOT, get_settings
from .tools import ToolError, read_files

server = MCPServer(
    name="agent-factory",
    title="Agent Factory",
    description="Local-first factory that designs and runs AI agent teams for small businesses.",
    instructions=(
        "Use these tools to inspect the Agent Factory and run its agents. Agents only write drafts. "
        "You cannot approve, reject or send drafts: tell the user to review them in the dashboard at "
        "http://127.0.0.1:8000/approvals. Runs on a local model can take several minutes; after run_agent, "
        "check progress with get_run."
    ),
    version="0.1.0",
)


def _conn():
    return db.connect()


def _agent(conn, business: str, agent: str):
    row = conn.execute(
        """SELECT a.*, b.slug AS business_slug FROM agents a JOIN businesses b ON b.id = a.business_id
           WHERE b.slug = ? AND a.slug = ?""", (business, agent)).fetchone()
    if row is None:
        names = [r[0] for r in conn.execute(
            "SELECT a.slug FROM agents a JOIN businesses b ON b.id = a.business_id WHERE b.slug = ?", (business,))]
        raise ValueError(f"No agent '{agent}' in '{business}'. Agents: {', '.join(names) or 'none'}")
    return row


@server.tool()
def factory_status() -> str:
    """Overview: model provider, businesses, each agent's state and last run, drafts waiting for approval."""
    conn = _conn()
    s = get_settings()
    lines = [f"Provider: {s.llm_provider} ({s.ollama_model if s.llm_provider == 'ollama' else s.default_model})"]
    for b in conn.execute("SELECT * FROM businesses ORDER BY name"):
        lines.append(f"\n{b['name']} ({b['slug']}): {b['description'][:120]}")
        for a in conn.execute("SELECT * FROM agents WHERE business_id = ? ORDER BY id", (b["id"],)):
            r = conn.execute("SELECT id, status, summary FROM runs WHERE agent_id = ? ORDER BY id DESC LIMIT 1",
                             (a["id"],)).fetchone()
            last = f"run #{r['id']} {r['status']}: {(r['summary'] or '').splitlines()[0][:100] if r['summary'] else ''}" if r else "never run"
            lines.append(f"  - {a['slug']} [{a['status']}] {last}")
    pending = conn.execute("SELECT COUNT(*) FROM approvals WHERE status = 'pending'").fetchone()[0]
    lines.append(f"\nDrafts waiting for human approval: {pending} (review at http://127.0.0.1:8000/approvals)")
    return "\n".join(lines)


@server.tool()
def list_agents(business: str = "nexora") -> str:
    """List a business's agents with role, tools, schedule and state."""
    conn = _conn()
    out = []
    for a in conn.execute("""SELECT a.* FROM agents a JOIN businesses b ON b.id = a.business_id
                             WHERE b.slug = ? ORDER BY a.id""", (business,)):
        try:
            import yaml
            cfg = yaml.safe_load(Path(a["config_path"]).read_text(encoding="utf-8"))
        except Exception:
            cfg = {}
        out.append(f"- {a['slug']} [{a['status']}]: {a['role']}\n  tools: {', '.join(cfg.get('tools', []))}; "
                   f"schedule: {cfg.get('schedule', '?')}; workflow: {cfg.get('workflow', 'agent loop')}")
    return "\n".join(out) or f"No agents for '{business}'."


@server.tool()
def get_leads(business: str = "nexora", limit: int = 20) -> str:
    """Rows of the Lead Finder's leads.xlsx (name, website, country, industry, contact, reason)."""
    from openpyxl import load_workbook

    path = BUSINESSES_DIR / business / "outputs" / "lead-finder" / "leads.xlsx"
    if not path.exists():
        return "No leads yet. Run the lead-finder agent first."
    rows = list(load_workbook(path, read_only=True).active.iter_rows(values_only=True))
    header, body = rows[0], rows[1:]
    out = [f"{len(body)} leads (showing {min(limit, len(body))}):"]
    for r in body[: max(1, min(limit, 200))]:
        d = dict(zip(header, r))
        out.append(f"- {d.get('name')} | {d.get('country')} | {d.get('industry')} | {d.get('website')} | "
                   f"{d.get('contact')}\n  why: {d.get('reason_fit')}")
    return "\n".join(out)


@server.tool()
def list_drafts(status: str = "pending", limit: int = 20) -> str:
    """Drafts written by agents (status: pending, approved, rejected, superseded or all). Read-only."""
    conn = _conn()
    where, args = ("", ()) if status == "all" else ("WHERE status = ?", (status,))
    rows = conn.execute(f"SELECT id, status, payload FROM approvals {where} ORDER BY id DESC LIMIT ?",
                        (*args, max(1, min(limit, 100)))).fetchall()
    out = []
    for r in rows:
        p = json.loads(r["payload"])
        out.append(f"#{r['id']} [{r['status']}] {p.get('language', '')} to {p.get('to')}\n"
                   f"  Subject: {p.get('subject')}\n  {p.get('body', '')[:400]}")
    footer = "\nApprove or reject these in the dashboard: http://127.0.0.1:8000/approvals"
    return ("\n".join(out) or f"No {status} drafts.") + footer


@server.tool()
def read_output(path: str, business: str = "nexora") -> str:
    """Read or list files in a business folder, e.g. 'outputs', 'outputs/market-researcher/documents',
    'outputs/proposal-writer/documents/proposal-BSO.md'. Read-only; cannot leave the business folder."""
    ctx = type("Ctx", (), {"business_slug": business, "businesses_dir": None})()
    try:
        return read_files.handle({"path": path}, ctx)
    except ToolError as e:
        return f"Error: {e}"


@server.tool()
def run_agent(agent: str, business: str = "nexora") -> str:
    """Start an agent run in the background (drafts only, nothing is sent). Returns at once; use get_run."""
    conn = _conn()
    a = _agent(conn, business, agent)
    if a["status"] != "stopped":
        return f"{agent} is already {a['status']}. Use get_run to follow it."
    run_py = Path(a["config_path"]).with_name("run.py")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    subprocess.Popen([sys.executable, str(run_py)], cwd=str(PROJECT_ROOT), stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, creationflags=flags)
    db.log_action(conn, "mcp", "agent_start_requested", {"business": business, "agent": agent})
    return (f"Started {agent} for {business}. On a local model this takes a few minutes. "
            f"Call get_run(agent='{agent}') to see progress.")


@server.tool()
def get_run(agent: str = "", run_id: int = 0, business: str = "nexora") -> str:
    """Status, summary and recent steps of a run (by run_id, or the latest run of an agent)."""
    conn = _conn()
    if run_id:
        run = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
    else:
        a = _agent(conn, business, agent)
        run = conn.execute("SELECT * FROM runs WHERE agent_id = ? ORDER BY id DESC LIMIT 1", (a["id"],)).fetchone()
    if run is None:
        return "No run found."
    steps = conn.execute("""SELECT ts, action, detail FROM action_log WHERE json_extract(detail, '$.run_id') = ?
                            ORDER BY id DESC LIMIT 15""", (run["id"],)).fetchall()
    files = [r[0] for r in conn.execute("SELECT path FROM outputs WHERE run_id = ?", (run["id"],))]
    out = [f"Run #{run['id']}: {run['status']} (started {run['started_at']}, finished {run['finished_at'] or '-'})",
           f"Summary: {run['summary'] or '(still working)'}"]
    if files:
        out.append("Files: " + ", ".join(Path(f).name for f in files))
    out.append("Latest steps:")
    out += [f"  {s['ts'][11:19]} {s['action']} {s['detail'][:140]}" for s in reversed(steps)]
    return "\n".join(out)


@server.tool()
def stop_agent(agent: str, business: str = "nexora") -> str:
    """Ask a running agent to stop after its current step."""
    conn = _conn()
    a = _agent(conn, business, agent)
    if a["status"] not in ("running", "starting"):
        return f"{agent} is not running ({a['status']})."
    conn.execute("UPDATE agents SET status = 'stopping' WHERE id = ?", (a["id"],))
    conn.commit()
    db.log_action(conn, "mcp", "agent_stop_requested", {"business": business, "agent": agent})
    return f"Asked {agent} to stop after its current step."


def main() -> None:
    server.run("stdio")


if __name__ == "__main__":
    main()
