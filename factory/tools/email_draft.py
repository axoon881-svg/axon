"""Email/message drafting. Drafts only: each one goes to the approval queue and is never sent by the agent."""
from __future__ import annotations

import re
from typing import Any

from .. import db

NAME = "email_draft"

DEFINITION = {
    "name": "email_draft",
    "description": "Save an email or message DRAFT for the owner to review. It is NOT sent. "
    "The owner approves or rejects every draft on the dashboard.",
    "strict": True,
    "input_schema": {
        "type": "object",
        "properties": {
            "to": {"type": "string", "description": "Recipient email or name, e.g. 'info@company.com'"},
            "subject": {"type": "string"},
            "body": {"type": "string", "description": "Full message text"},
            "language": {"type": "string", "description": "Language of the message, e.g. English, Russian, Turkish, Uzbek"},
            "context": {"type": "string", "description": "Which lead or incoming question this is for, and why"},
        },
        "required": ["to", "subject", "body", "language", "context"],
        "additionalProperties": False,
    },
}


def handle(tool_input: dict[str, Any], ctx: Any) -> str:
    from . import ToolError

    body = str(tool_input.get("body", "")).strip()
    if not body:
        raise ToolError("Draft body is empty.")
    payload = {k: str(tool_input.get(k, "")).strip() for k in ("to", "subject", "body", "language", "context")}
    payload["agent"] = ctx.agent_slug
    approval_id = db.request_approval(ctx.conn, "email", payload, run_id=ctx.run_id)

    folder = ctx.output_dir / "drafts"
    folder.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^\w.-]+", "_", payload["to"])[:40] or "draft"
    path = folder / f"{approval_id:04d}_{safe}.md"
    path.write_text(
        f"# Draft #{approval_id} (NOT SENT, awaiting approval)\n\n"
        f"**To:** {payload['to']}  \n**Subject:** {payload['subject']}  \n"
        f"**Language:** {payload['language']}  \n**Context:** {payload['context']}\n\n---\n\n{payload['body']}\n",
        encoding="utf-8",
    )
    return f"Draft #{approval_id} saved for owner approval (file: {path.name}). It has NOT been sent."
