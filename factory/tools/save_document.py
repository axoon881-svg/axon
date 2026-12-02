"""Save a Markdown document (proposal, weekly report...) in the agent's output folder."""
from __future__ import annotations

import re
from typing import Any

NAME = "save_document"

DEFINITION = {
    "name": "save_document",
    "description": "Save a Markdown document (e.g. a service proposal or a weekly report) to your output folder. "
    "Saving does not send it to anyone.",
    "strict": True,
    "input_schema": {
        "type": "object",
        "properties": {
            "filename": {"type": "string", "description": "Name without folder, e.g. 'proposal-acme'"},
            "content": {"type": "string", "description": "Full Markdown text"},
        },
        "required": ["filename", "content"],
        "additionalProperties": False,
    },
}


def handle(tool_input: dict[str, Any], ctx: Any) -> str:
    from . import ToolError

    name = re.sub(r"[^\w-]+", "_", str(tool_input.get("filename", "")).removesuffix(".md")).strip("_")[:80]
    content = str(tool_input.get("content", ""))
    if not name or not content.strip():
        raise ToolError("filename and content are required.")
    folder = ctx.output_dir / "documents"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}.md"
    path.write_text(content, encoding="utf-8")
    return f"Saved documents/{path.name} ({len(content)} characters)."
