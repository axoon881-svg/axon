"""Agent runner: runs one agent from its agent.yaml.

The loop: send the task to Claude with the agent's tools -> run any local tool Claude asks for
(through factory.tools, which logs every call) -> send results back -> repeat until Claude finishes,
the turn limit is hit, or someone asks the agent to stop. Outbound actions only ever create drafts
in the approval queue (see factory/tools/email_draft.py); nothing is sent from here.
"""
from __future__ import annotations

import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

import json

from . import db, llm, tools
from .config import PROJECT_ROOT, get_settings
from .tools import telegram

OLLAMA_TOOL_RESULT_CHARS = 6000  # keep local-model context small
OLLAMA_HINT = """

How to use tools: call them with the tool-calling feature (do not describe the call in text).
Work step by step: search, read, then save. When the job is finished, reply with a short plain-text
summary and no tool call."""


class RunStopped(Exception):
    pass


def load_config(config_path: Path) -> dict[str, Any]:
    return yaml.safe_load(Path(config_path).read_text(encoding="utf-8"))


def _agent_row(conn: sqlite3.Connection, cfg: dict[str, Any]) -> sqlite3.Row:
    row = conn.execute(
        "SELECT a.id, a.status FROM agents a JOIN businesses b ON b.id = a.business_id WHERE b.slug = ? AND a.slug = ?",
        (cfg["business"], cfg["slug"]),
    ).fetchone()
    if row is None:
        raise ValueError(f"Agent {cfg['business']}/{cfg['slug']} is not registered. Run the generator first.")
    return row


def _set_status(conn: sqlite3.Connection, agent_id: int, status: str) -> None:
    conn.execute("UPDATE agents SET status = ? WHERE id = ?", (status, agent_id))
    conn.commit()


def request_stop(conn: sqlite3.Connection, agent_id: int) -> None:
    """Ask a running agent to stop after its current step (used by the dashboard)."""
    conn.execute("UPDATE agents SET status = 'stopping' WHERE id = ? AND status = 'running'", (agent_id,))
    conn.commit()
    db.log_action(conn, "user", "agent_stop_requested", {"agent_id": agent_id})


def _stop_requested(conn: sqlite3.Connection, agent_id: int) -> bool:
    return conn.execute("SELECT status FROM agents WHERE id = ?", (agent_id,)).fetchone()["status"] == "stopping"


def _new_files(folder: Path, since: float) -> list[Path]:
    if not folder.exists():
        return []
    return sorted(p for p in folder.rglob("*") if p.is_file() and p.stat().st_mtime >= since)


def run_agent(
    config_path: Path,
    conn: sqlite3.Connection | None = None,
    client: Any = None,
    task: str | None = None,
    notify: bool = True,
    provider: str | None = None,
) -> dict[str, Any]:
    """Run an agent once. Returns {"run_id", "status", "summary", "files"}."""
    cfg = load_config(config_path)
    conn = conn or db.connect()
    agent = _agent_row(conn, cfg)
    if agent["status"] in ("running", "stopping"):
        raise ValueError(f"{cfg['name']} is already running.")
    # 'starting' = the dashboard claimed this agent a moment ago and handed the run to us.

    output_dir = Path(cfg["output_dir"])
    if not output_dir.is_absolute():
        output_dir = PROJECT_ROOT / output_dir
    output_dir.mkdir(parents=True, exist_ok=True)

    cur = conn.execute("INSERT INTO runs (agent_id, started_at) VALUES (?, ?)", (agent["id"], db.now()))
    conn.commit()
    run_id = cur.lastrowid
    _set_status(conn, agent["id"], "running")
    db.log_action(conn, cfg["slug"], "run_started", {"run_id": run_id})
    started = time.time() - 1

    provider = (provider or cfg.get("provider") or get_settings().llm_provider).lower()
    ctx = tools.ToolContext(conn=conn, agent_slug=cfg["slug"], business_slug=cfg["business"],
                            output_dir=output_dir, run_id=run_id, provider=provider)
    db.log_action(conn, cfg["slug"], "run_provider", {"run_id": run_id, "provider": provider,
                  "model": (cfg.get("ollama_model") or get_settings().ollama_model) if provider == "ollama"
                  else cfg.get("model")})
    status, summary = "failed", ""
    try:
        the_task = task or cfg.get("task", "Do your job.")
        from .workflows import WORKFLOWS

        def check_stop() -> None:
            if _stop_requested(conn, agent["id"]):
                raise RunStopped()

        if provider == "ollama" and cfg.get("workflow") in WORKFLOWS:
            db.log_action(conn, cfg["slug"], "run_mode", {"run_id": run_id, "mode": "guided", "workflow": cfg["workflow"]})
            summary = WORKFLOWS[cfg["workflow"]](cfg, ctx, the_task, check_stop)
        elif provider == "ollama":
            summary = _loop_ollama(cfg, ctx, the_task, agent["id"])
        else:
            summary = _loop(cfg, ctx, client or llm._claude_client(), the_task, agent["id"])
        status = "done"
    except RunStopped:
        status, summary = "stopped", "Stopped on request."
    except (llm.LLMError, ValueError) as e:
        summary = f"Error: {e}"
    except Exception as e:  # keep the run record honest even on unexpected errors
        summary = f"Unexpected error: {e.__class__.__name__}: {e}"
        raise
    finally:
        files = []
        if status == "done" and summary:
            report = output_dir / f"report-{datetime.now():%Y%m%d-%H%M%S}.md"
            report.write_text(f"# {cfg['name']}, run #{run_id}\n\n{summary}\n", encoding="utf-8")
        for f in _new_files(output_dir, started):
            kind = {"xlsx": "spreadsheet", "csv": "spreadsheet", "md": "draft" if f.parent.name == "drafts" else "report"}.get(
                f.suffix.lstrip("."), "file")
            conn.execute("INSERT INTO outputs (run_id, kind, path, created_at) VALUES (?, ?, ?, ?)",
                         (run_id, kind, str(f), db.now()))
            files.append(str(f))
        conn.execute("UPDATE runs SET finished_at = ?, status = ?, summary = ? WHERE id = ?",
                     (db.now(), status, summary[:4000], run_id))
        conn.commit()
        _set_status(conn, agent["id"], "stopped")
        db.log_action(conn, cfg["slug"], "run_finished", {"run_id": run_id, "status": status, "files": len(files)})

    if notify:
        pending = conn.execute("SELECT COUNT(*) FROM approvals WHERE run_id = ? AND status = 'pending'", (run_id,)).fetchone()[0]
        note = f"{cfg['name']} ({cfg['business']}): run #{run_id} {status}. {len(files)} file(s)"
        note += f", {pending} draft(s) waiting for your approval." if pending else "."
        try:
            telegram.send(note)
        except tools.ToolError:
            pass  # an alert failing must not fail the run
    return {"run_id": run_id, "status": status, "summary": summary, "files": files}


def _loop(cfg: dict[str, Any], ctx: tools.ToolContext, client: Any, task: str, agent_id: int) -> str:
    import anthropic

    definitions = tools.get_definitions(cfg.get("tools", []))
    messages: list[dict[str, Any]] = [{"role": "user", "content": f"Today is {datetime.now():%Y-%m-%d}. {task}"}]
    max_turns = int(cfg.get("max_turns", 20))

    for turn in range(1, max_turns + 1):
        if _stop_requested(ctx.conn, agent_id):
            raise RunStopped()
        kwargs: dict[str, Any] = dict(
            model=cfg.get("model", "claude-opus-5-5"),
            max_tokens=16000,
            system=cfg["system_prompt"],
            messages=messages,
            output_config={"effort": cfg.get("effort", "medium")},
            betas=[llm.FALLBACK_BETA],
            fallbacks="default",
        )
        if definitions:
            kwargs["tools"] = definitions
        try:
            response = client.beta.messages.create(**kwargs)
        except anthropic.APIError as e:
            raise llm.LLMError(llm.friendly_error(e)) from e

        usage = getattr(response, "usage", None)
        db.log_action(ctx.conn, cfg["slug"], "model_turn", {
            "run_id": ctx.run_id, "turn": turn, "stop_reason": response.stop_reason,
            "in": getattr(usage, "input_tokens", None), "out": getattr(usage, "output_tokens", None),
        })
        # Always pass Claude's content back unchanged (thinking and server-tool blocks included).
        messages.append({"role": "assistant", "content": response.content})

        if response.stop_reason == "refusal":
            raise llm.LLMError("Claude declined to continue this task.")
        if response.stop_reason == "pause_turn":
            continue  # a long server-side web search paused; re-send to let it continue
        tool_uses = [b for b in response.content if getattr(b, "type", "") == "tool_use"]
        if response.stop_reason == "max_tokens":
            # A cut-off tool call may have incomplete input: never run it, ask Claude to redo it.
            cut = [{"type": "tool_result", "tool_use_id": b.id, "is_error": True,
                    "content": "Your reply was cut off before this call was complete; it was not run. Try again."}
                   for b in tool_uses]
            messages.append({"role": "user", "content": cut + [
                {"type": "text", "text": "Your reply was cut off. Continue, more briefly."}]})
            continue

        if not tool_uses:
            return llm.extract_text(response.content) or "(finished with no summary)"

        results = []
        for block in tool_uses:
            text, is_error = tools.execute(block.name, dict(block.input or {}), ctx)
            results.append({"type": "tool_result", "tool_use_id": block.id, "content": text, "is_error": is_error})
        messages.append({"role": "user", "content": results})  # all results in one message

    raise llm.LLMError(f"Stopped after {max_turns} turns without finishing (max_turns in agent.yaml).")


def _parse_args(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except json.JSONDecodeError:
            return {}
    return {}


def _calls_from_text(text: str, names: set[str]) -> list[dict[str, Any]]:
    """Small models sometimes write a tool call as JSON text instead of using tool calling. Rescue it."""
    clean = llm.strip_thinking(text)
    if '"name"' not in clean:
        return []
    try:
        obj = llm.parse_json(clean)
    except llm.LLMError:
        return []
    items = obj if isinstance(obj, list) else [obj]
    calls = []
    for it in items:
        if isinstance(it, dict) and it.get("name") in names:
            calls.append({"function": {"name": it["name"], "arguments": it.get("arguments") or it.get("parameters") or {}}})
    return calls


def _loop_ollama(cfg: dict[str, Any], ctx: tools.ToolContext, task: str, agent_id: int) -> str:
    names = list(cfg.get("tools", []))
    definitions = tools.get_definitions(names, provider="ollama")
    model = cfg.get("ollama_model") or None  # default: OLLAMA_MODEL from .env
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": cfg["system_prompt"] + OLLAMA_HINT},
        {"role": "user", "content": f"Today is {datetime.now():%Y-%m-%d}. {task}"},
    ]
    max_turns = int(cfg.get("max_turns", 20))
    nudged = False

    for turn in range(1, max_turns + 1):
        if _stop_requested(ctx.conn, agent_id):
            raise RunStopped()
        data = llm.ollama_chat(messages, tools=definitions or None, model=model)
        msg = data.get("message") or {}
        content = msg.get("content") or ""
        calls = msg.get("tool_calls") or _calls_from_text(content, set(names))
        db.log_action(ctx.conn, cfg["slug"], "model_turn", {
            "run_id": ctx.run_id, "turn": turn, "provider": "ollama", "model": data.get("model"),
            "tool_calls": [c.get("function", {}).get("name") for c in calls],
            "in": data.get("prompt_eval_count"), "out": data.get("eval_count"),
        })
        assistant: dict[str, Any] = {"role": "assistant", "content": content}
        if msg.get("tool_calls"):
            assistant["tool_calls"] = msg["tool_calls"]
        messages.append(assistant)

        if not calls:
            text = llm.strip_thinking(content)
            if text:
                return text
            if nudged:
                return "(finished with no summary)"
            nudged = True
            messages.append({"role": "user", "content": "Please continue, or give your final summary if you are done."})
            continue

        for call in calls:
            fn = call.get("function") or {}
            name = str(fn.get("name", ""))
            if name not in names:
                text, is_error = f"Error: unknown tool '{name}'. Available: {', '.join(names)}", True
            else:
                text, is_error = tools.execute(name, _parse_args(fn.get("arguments")), ctx)
            if len(text) > OLLAMA_TOOL_RESULT_CHARS:
                text = text[:OLLAMA_TOOL_RESULT_CHARS] + "\n[shortened]"
            messages.append({"role": "tool", "tool_name": name, "content": text})

    raise llm.LLMError(f"Stopped after {max_turns} turns without finishing (max_turns in agent.yaml).")


def main(config_path: Path) -> int:
    for stream in (sys.stdout,):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    cfg = load_config(config_path)
    print(f"Running {cfg['name']}...")
    try:
        result = run_agent(config_path)
    except (ValueError, llm.LLMError) as e:
        print(f"Error: {e}")
        return 2
    print(f"\nRun #{result['run_id']}: {result['status']}\n\n{result['summary']}")
    for f in result["files"]:
        print(f"  saved: {f}")
    return 0 if result["status"] == "done" else 1
