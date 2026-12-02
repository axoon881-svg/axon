"""Ready-made business templates (YAML files in this folder)."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from ..designer import _clean_agent

TEMPLATES_DIR = Path(__file__).resolve().parent


def available() -> list[str]:
    return sorted(p.stem for p in TEMPLATES_DIR.glob("*.yaml"))


def load(name: str) -> dict[str, Any]:
    path = TEMPLATES_DIR / f"{name}.yaml"
    if name not in available():
        raise ValueError(f"No template '{name}'. Available: {', '.join(available()) or 'none'}")
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def agents(tpl: dict[str, Any]) -> list[dict[str, Any]]:
    """Template agents, cleaned exactly like designer output (unknown tools dropped, not approved).
    Template-only settings (workflow, search_queries, target_leads...) are carried over."""
    out = []
    for raw in tpl.get("agents", []):
        agent = _clean_agent(raw)
        for key in EXTRA_KEYS:
            if key in raw:
                agent[key] = raw[key]
        out.append(agent)
    return out


EXTRA_KEYS = ("workflow", "search_queries", "target_leads", "max_leads_per_query", "target_countries",
              "max_leads_per_run", "pages_to_read", "max_turns", "ollama_model", "brief", "category", "library_key",
              "doc_language", "post_language")
