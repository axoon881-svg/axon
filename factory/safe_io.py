"""Crash-safe file writes and text cleaning for model output."""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import yaml

_BAD_CHARS = re.compile(r"[\ud800-\udfff\x00-\x08\x0b\x0c\x0e-\x1f]")


def clean_text(value: Any) -> Any:
    """Remove characters that can't be stored (lone surrogates, control chars) from strings, recursively."""
    if isinstance(value, str):
        return _BAD_CHARS.sub("", value)
    if isinstance(value, list):
        return [clean_text(v) for v in value]
    if isinstance(value, dict):
        return {k: clean_text(v) for k, v in value.items()}
    return value


def write_text_atomic(path: Path, text: str) -> None:
    """Write to a temporary file, then swap it in, so a failure never leaves an empty or half-written file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    data = clean_text(text).encode("utf-8", "replace")
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def write_yaml(path: Path, data: Any) -> None:
    write_text_atomic(path, yaml.safe_dump(clean_text(data), allow_unicode=True, sort_keys=False, width=100))
