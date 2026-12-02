"""Website languages: English (source), Russian, Kazakh, Uzbek (Latin).

Texts live in site/i18n/<lang>.yaml. Missing keys in a translation fall back to English, so the site never
shows a blank. The language comes from ?lang=xx (remembered in a cookie), else the browser's language, else English.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from .config import PROJECT_ROOT

I18N_DIR = PROJECT_ROOT / "site" / "i18n"
LANGUAGES = {"en": "English", "ru": "Русский", "kk": "Қазақша", "uz": "O‘zbekcha"}
DEFAULT = "en"
COOKIE = "lang"
# For prompts to the model: which language to write questions/reasons in.
MODEL_LANGUAGE = {"en": "English", "ru": "Russian", "kk": "Kazakh (Cyrillic script)", "uz": "Uzbek (Latin script)"}
# Tested on this laptop: llama3.2 writes poor Kazakh/Uzbek (wrong language, repetition), gemma3 does much better.
MODEL_FOR_LANG = {"kk": "gemma3:4b", "uz": "gemma3:4b"}
# Languages where the model's own clarifying questions were unreliable: use the hand-translated questions.
USE_FIXED_QUESTIONS = {"kk", "uz"}


def _merge(base: Any, over: Any) -> Any:
    if isinstance(base, dict) and isinstance(over, dict):
        out = dict(base)
        for k, v in over.items():
            out[k] = _merge(base.get(k), v) if k in base else v
        return out
    return base if over in (None, "", [], {}) else over


@lru_cache(maxsize=16)
def _load(lang: str, mtime: float) -> dict[str, Any]:  # mtime busts the cache when a file is edited
    en = yaml.safe_load((I18N_DIR / "en.yaml").read_text(encoding="utf-8"))
    if lang == "en":
        return en
    path = I18N_DIR / f"{lang}.yaml"
    return _merge(en, yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {})


def texts(lang: str) -> dict[str, Any]:
    lang = lang if lang in LANGUAGES else DEFAULT
    mtime = max(p.stat().st_mtime for p in I18N_DIR.glob("*.yaml"))
    return _load(lang, mtime)


def pick_language(query_lang: str | None, cookie_lang: str | None, accept_language: str | None) -> str:
    for cand in (query_lang, cookie_lang):
        if cand in LANGUAGES:
            return cand
    for part in (accept_language or "").split(","):
        code = part.split(";")[0].strip().lower()[:2]
        if code in LANGUAGES:
            return code
    return DEFAULT
