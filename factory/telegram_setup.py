"""Guided Telegram setup: check the bot token, find YOUR chat id, save both to .env, send a test alert."""
from __future__ import annotations

import re
import time
from typing import Callable

import httpx

API = "https://api.telegram.org/bot{token}/{method}"
TOKEN_RE = re.compile(r"^\d{5,}:[A-Za-z0-9_-]{30,}$")


class SetupError(Exception):
    pass


def _call(client: httpx.Client, token: str, method: str, **params) -> dict:
    try:
        r = client.post(API.format(token=token, method=method), json=params)
    except httpx.HTTPError as e:
        raise SetupError(f"Could not reach Telegram ({e.__class__.__name__}). Check your internet connection.") from e
    data = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    if r.status_code == 401:
        raise SetupError("Telegram says this bot token is wrong. Copy it again from @BotFather.")
    if not data.get("ok"):
        raise SetupError(f"Telegram error: {data.get('description', f'HTTP {r.status_code}')}")
    return data["result"]


def check_token(client: httpx.Client, token: str) -> str:
    """Returns the bot's @username."""
    if not TOKEN_RE.match(token):
        raise SetupError("That doesn't look like a bot token (it looks like 123456789:AAH...).")
    return _call(client, token, "getMe")["username"]


def wait_for_private_chat(client: httpx.Client, token: str, timeout_s: int = 120,
                          clock: Callable[[], float] = time.monotonic) -> tuple[int, str]:
    """Wait until someone writes to the bot in a private chat. Returns (chat_id, first_name)."""
    deadline = clock() + timeout_s
    offset = None
    while clock() < deadline:
        params = {"timeout": 20, "allowed_updates": ["message"]}
        if offset is not None:
            params["offset"] = offset
        for update in _call(client, token, "getUpdates", **params):
            offset = update["update_id"] + 1
            chat = (update.get("message") or {}).get("chat") or {}
            if chat.get("type") == "private":
                return chat["id"], chat.get("first_name", "")
    raise SetupError("No message reached the bot in time. Open the bot in Telegram, press Start, and run setup again.")


def send_message(client: httpx.Client, token: str, chat_id: int | str, text: str) -> None:
    _call(client, token, "sendMessage", chat_id=chat_id, text=text)
