"""Telegram alerts to the business owner's own chat (TELEGRAM_CHAT_ID in .env). Never to clients."""
from __future__ import annotations

from typing import Any, Callable

import httpx

from ..config import get_settings

NAME = "telegram_notify"
MAX_LEN = 3500

DEFINITION = {
    "name": "telegram_notify",
    "description": "Send a short alert to the business OWNER's Telegram (e.g. 'Found 10 new leads'). "
    "It cannot message clients or anyone else.",
    "strict": True,
    "input_schema": {
        "type": "object",
        "properties": {"message": {"type": "string", "description": "Short alert text for the owner"}},
        "required": ["message"],
        "additionalProperties": False,
    },
}

http_client: Callable[[], httpx.Client] = lambda: httpx.Client(timeout=15)


def send(text: str) -> str:
    """Send to the owner's chat. Usable by the runner directly (e.g. 'run finished')."""
    from . import ToolError

    s = get_settings()
    if not (s.telegram_bot_token and s.telegram_chat_id):
        return "Telegram is not set up (TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID empty); alert only logged."
    text = text.strip()[:MAX_LEN]
    if not text:
        raise ToolError("Message is empty.")
    try:
        with http_client() as client:
            r = client.post(
                f"https://api.telegram.org/bot{s.telegram_bot_token}/sendMessage",
                json={"chat_id": s.telegram_chat_id, "text": text},
            )
    except httpx.HTTPError as e:
        raise ToolError(f"Could not reach Telegram: {e.__class__.__name__}") from e
    if r.status_code != 200 or not r.json().get("ok"):
        raise ToolError(f"Telegram refused the message (HTTP {r.status_code}).")
    return "Alert sent to the owner's Telegram."


def handle(tool_input: dict[str, Any], ctx: Any) -> str:
    return send(str(tool_input.get("message", "")))
