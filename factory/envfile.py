"""Update values in .env without disturbing the rest of the file (used by the setup helpers)."""
from __future__ import annotations

import re
from pathlib import Path

from .config import PROJECT_ROOT

ENV_PATH = PROJECT_ROOT / ".env"


def set_values(values: dict[str, str], path: Path | None = None) -> Path:
    path = path or ENV_PATH
    if path.exists():
        text = path.read_text(encoding="utf-8-sig")
    else:
        example = path.with_name(".env.example")
        text = example.read_text(encoding="utf-8") if example.exists() else ""
    for key, value in values.items():
        if "\n" in value or "\r" in value:
            raise ValueError(f"{key} must be a single line.")
        line = f"{key}={value}"
        pattern = rf"^{re.escape(key)}=.*$"
        if re.search(pattern, text, flags=re.M):
            text = re.sub(pattern, lambda _: line, text, flags=re.M)
        else:
            text = text.rstrip("\n") + f"\n{line}\n"
    path.write_text(text, encoding="utf-8")
    return path
