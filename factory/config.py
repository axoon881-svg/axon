"""Settings loaded from the .env file. API keys are never hard-coded."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BUSINESSES_DIR = PROJECT_ROOT / "businesses"

load_dotenv(PROJECT_ROOT / ".env")


@dataclass(frozen=True)
class Settings:
    anthropic_api_key: str
    default_model: str
    llm_provider: str          # "ollama" (default) or "anthropic"
    ollama_url: str
    ollama_model: str
    ollama_num_ctx: int
    telegram_bot_token: str
    telegram_chat_id: str
    database_path: Path


def _provider() -> str:
    """PROVIDER=ollama|anthropic (default ollama). Older .env files used LLM_PROVIDER=claude."""
    value = (os.getenv("PROVIDER") or os.getenv("LLM_PROVIDER") or "ollama").strip().lower()
    return "anthropic" if value in ("anthropic", "claude") else "ollama"


def get_settings() -> Settings:
    db_path = Path(os.getenv("DATABASE_PATH", "data/factory.db"))
    if not db_path.is_absolute():
        db_path = PROJECT_ROOT / db_path
    return Settings(
        anthropic_api_key=os.getenv("ANTHROPIC_API_KEY", ""),
        default_model=os.getenv("DEFAULT_MODEL", "claude-opus-5-5"),
        llm_provider=_provider(),
        ollama_url=os.getenv("OLLAMA_URL", "http://localhost:11434").rstrip("/"),
        ollama_model=os.getenv("OLLAMA_MODEL", "qwen3:4b"),
        ollama_num_ctx=int(os.getenv("OLLAMA_NUM_CTX", "16384")),
        telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN", ""),
        telegram_chat_id=os.getenv("TELEGRAM_CHAT_ID", ""),
        database_path=db_path,
    )
