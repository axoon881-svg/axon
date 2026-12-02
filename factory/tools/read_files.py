"""Read files inside the agent's own business folder (e.g. the Lead Finder's leads.xlsx). Read-only."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from openpyxl import load_workbook

from ..config import BUSINESSES_DIR

NAME = "read_files"
MAX_CHARS = 30_000
TEXT_SUFFIXES = {".md", ".txt", ".csv", ".yaml", ".yml", ".json", ".eml"}

DEFINITION = {
    "name": "read_files",
    "description": "List or read files in this business's folder, e.g. 'outputs/lead-finder/leads.xlsx' or "
    "'outputs/lead-finder'. Spreadsheets are returned as rows. Read-only; cannot leave the business folder.",
    "strict": True,
    "input_schema": {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Path relative to the business folder; '' or 'outputs' to list"},
        },
        "required": ["path"],
        "additionalProperties": False,
    },
}


def business_root(ctx: Any) -> Path:
    base = getattr(ctx, "businesses_dir", None) or BUSINESSES_DIR
    return (Path(base) / ctx.business_slug).resolve()


def safe_path(root: Path, rel: str) -> Path:
    from . import ToolError

    target = (root / rel.replace("\\", "/").lstrip("/")).resolve()
    if not target.is_relative_to(root):
        raise ToolError("That path is outside this business's folder.")
    if target.name == ".env" or any(part.startswith(".") for part in target.relative_to(root).parts):
        raise ToolError("Hidden files cannot be read.")
    return target


def handle(tool_input: dict[str, Any], ctx: Any) -> str:
    from . import ToolError

    root = business_root(ctx)
    target = safe_path(root, str(tool_input.get("path", "")))
    if not target.exists():
        raise ToolError(f"Not found: {tool_input.get('path')}")
    if target.is_dir():
        items = sorted(p for p in target.rglob("*") if p.is_file() and not any(
            part.startswith(".") for part in p.relative_to(root).parts))[:200]
        if not items:
            return "(empty folder)"
        return "\n".join(f"{p.relative_to(root).as_posix()}  ({p.stat().st_size} bytes)" for p in items)

    if target.suffix == ".xlsx":
        ws = load_workbook(target, read_only=True).active
        lines = [" | ".join("" if v is None else str(v) for v in row) for row in ws.iter_rows(values_only=True)]
        text = "\n".join(lines)
    elif target.suffix.lower() in TEXT_SUFFIXES:
        text = target.read_text(encoding="utf-8-sig", errors="replace")
    else:
        raise ToolError(f"Can't read {target.suffix} files.")
    if len(text) > MAX_CHARS:
        text = text[:MAX_CHARS] + "\n[file shortened]"
    return text
