"""Every new leader is announced in the Telegram channel: that post is the site's advertising loop."""
from __future__ import annotations

import logging
import threading

import httpx

from . import board, config

log = logging.getLogger("peshqadam")


def leader_text(p: board.Paid) -> str:
    site = config.site_url()
    lines = [f"👑 Yangi peshqadam: {p.title}", f"Jami: {board.fmt(p.total)} so'm"]
    if p.first_before_title:
        lines.append(f"{p.first_before_title} ikkinchi o'ringa tushdi.")
    lines.append(f"Undan o'tish uchun {board.fmt(p.total + config.STEP)} so'm kerak: {site}")
    return "\n".join(lines)


def send(text: str) -> None:
    token, chat = config.env("TELEGRAM_BOT_TOKEN"), config.env("TELEGRAM_CHANNEL_ID")
    if not (token and chat):
        return

    def go() -> None:
        try:
            httpx.post(f"https://api.telegram.org/bot{token}/sendMessage",
                       json={"chat_id": chat, "text": text, "disable_web_page_preview": False}, timeout=10)
        except Exception as e:  # an announcement must never break a payment
            log.warning("telegram post failed: %s", e)

    threading.Thread(target=go, daemon=True).start()


def on_paid(p: board.Paid) -> None:
    if p.took_first:
        send(leader_text(p))
