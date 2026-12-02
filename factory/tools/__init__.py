"""Tools library. Each tool has a definition (what Claude sees) and, unless Anthropic runs it, a handler.

    get_definitions(["web_search", "web_read"])  -> list for the API's `tools=` parameter
    execute("web_read", {"url": ...}, ctx)       -> text result, every call logged
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .. import db
from . import email_draft, inbox, read_files, save_document, spreadsheet, telegram, web_read, web_search


@dataclass
class ToolContext:
    conn: sqlite3.Connection
    agent_slug: str
    business_slug: str
    output_dir: Path
    run_id: int | None = None
    businesses_dir: Path | None = None  # defaults to the project's businesses/ folder
    provider: str = "anthropic"         # "ollama" switches web_search to the local search


class ToolError(Exception):
    """A tool failed in a way the agent should be told about (returned as an error result)."""


@dataclass(frozen=True)
class Tool:
    name: str
    definition: dict[str, Any]
    handler: Callable[[dict[str, Any], ToolContext], str] | None  # None = runs on Anthropic's servers
    # Used instead when the agent runs on a local model (PROVIDER=ollama), e.g. local web search.
    local_definition: dict[str, Any] | None = None
    local_handler: Callable[[dict[str, Any], ToolContext], str] | None = None


REGISTRY: dict[str, Tool] = {
    m.NAME: Tool(m.NAME, m.DEFINITION, getattr(m, "handle", None),
                 getattr(m, "LOCAL_DEFINITION", None), getattr(m, "handle_local", None))
    for m in (web_search, web_read, email_draft, spreadsheet, telegram, read_files, inbox, save_document)
}


def get_definitions(names: list[str], provider: str = "anthropic") -> list[dict[str, Any]]:
    """Tool list in the format the provider expects (Anthropic `tools=` or Ollama function tools)."""
    unknown = [n for n in names if n not in REGISTRY]
    if unknown:
        raise KeyError(f"Unknown tools: {', '.join(unknown)}")
    if provider != "ollama":
        return [REGISTRY[n].definition for n in names]
    out = []
    for n in names:
        d = REGISTRY[n].local_definition or REGISTRY[n].definition
        out.append({"type": "function", "function": {
            "name": d["name"], "description": d["description"], "parameters": d["input_schema"]}})
    return out


def is_server_tool(name: str) -> bool:
    return name in REGISTRY and REGISTRY[name].handler is None


def execute(name: str, tool_input: dict[str, Any], ctx: ToolContext) -> tuple[str, bool]:
    """Run a local tool. Returns (result_text, is_error). Never raises for tool failures."""
    tool = REGISTRY.get(name)
    handler = None
    if tool is not None:
        handler = tool.handler or (tool.local_handler if ctx.provider == "ollama" else None)
    if handler is None:
        result, is_error = f"Tool '{name}' cannot be run locally.", True
    else:
        try:
            result, is_error = handler(tool_input, ctx), False
        except (ToolError, ValueError, TypeError, KeyError) as e:
            result, is_error = f"Error: {e}", True
    db.log_action(ctx.conn, ctx.agent_slug, f"tool:{name}", {
        "run_id": ctx.run_id,
        "input": _short(tool_input),
        "ok": not is_error,
        "result": result[:300],
    })
    return result, is_error


def _short(value: Any, limit: int = 500) -> Any:
    text = json.dumps(value, ensure_ascii=False)
    return value if len(text) <= limit else text[:limit] + "..."
