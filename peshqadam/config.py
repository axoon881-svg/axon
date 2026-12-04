"""All settings come from the environment (.env). Amounts are whole so'm."""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent

MIN_FIRST = 10_000   # first payment for a new listing
MIN_TOPUP = 5_000    # any later payment
STEP = 1_000         # amounts are whole thousands; to pass someone you pay at least STEP more than them
MAX_AMOUNT = 500_000_000

CATEGORIES = {
    "dokon": "Do'kon",
    "kafe": "Kafe va restoran",
    "kanal": "Telegram kanal",
    "bloger": "Bloger",
    "xizmat": "Xizmat",
    "it": "IT va startap",
    "talim": "Ta'lim",
    "boshqa": "Boshqa",
}

BLOCKED_WORDS = (
    "casino", "kazino", "казино", "1xbet", "mostbet", "melbet", "stavka", "ставк", "bukmeker", "букмекер",
    "porn", "порн", "eskort", "эскорт", "intim", "интим", "narko", "нарко", "zakladka", "закладк",
    "vzlom", "взлом", "diplom sotiladi", "купить диплом",
)


def env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def db_path() -> Path:
    return Path(env("PESHQADAM_DB") or ROOT / "data" / "peshqadam.db")


def site_url() -> str:
    return env("SITE_URL", "http://localhost:8800").rstrip("/")


def dev_payments() -> bool:
    """A fake pay button for local testing. Never set on the real server."""
    return env("DEV_PAYMENTS") == "1"
