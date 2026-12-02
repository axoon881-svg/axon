"""Agent design: the factory proposes a team of agents. Nothing is generated until the user approves."""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import yaml

from . import db, llm
from .config import BUSINESSES_DIR
from .intake import slugify
from .safe_io import write_yaml
from .tool_catalog import TOOLS, catalog_text

DESIGN_SYSTEM = f"""You are the architect of an "Agent Factory". Design a small team (2-6) of specialised
AI agents for the business described by the user. Each agent must have one clear job.

Agents may only use these tools:
{catalog_text()}

Hard rules for every agent:
- Never send emails or messages to anyone except the owner; outbound text is a DRAFT for human approval.
- Never make payments or commitments on the business's behalf.

Return JSON:
{{"agents": [{{
  "name": "Lead Finder",
  "role": "one sentence",
  "instructions": "detailed working instructions, 4-10 sentences",
  "tools": ["web_search", "..."],
  "schedule": "manual | daily | weekly",
  "outputs": "what it produces and where"
}}]}}"""

VALID_SCHEDULES = {"manual", "daily", "weekly"}


def _clean_agent(raw: dict[str, Any]) -> dict[str, Any]:
    name = str(raw.get("name", "")).strip()
    if not name:
        raise llm.LLMError("Designer returned an agent without a name.")
    tools = [t for t in raw.get("tools", []) if t in TOOLS]
    schedule = str(raw.get("schedule", "manual")).lower()
    return {
        "name": name,
        "slug": slugify(name),
        "role": str(raw.get("role", "")).strip(),
        "instructions": str(raw.get("instructions", "")).strip(),
        "tools": tools,
        "schedule": schedule if schedule in VALID_SCHEDULES else "manual",
        "outputs": str(raw.get("outputs", "")).strip(),
        "approved": False,
    }


def propose_agents(profile: dict[str, Any], requested: list[str] | None = None, **llm_kw: Any) -> list[dict[str, Any]]:
    prompt = yaml.safe_dump(
        {k: profile.get(k) for k in ("name", "description", "goals", "clarifications")},
        allow_unicode=True,
        sort_keys=False,
    )
    if requested:
        prompt += "\nThe owner specifically wants these agents (include them, refine as needed):\n"
        prompt += "\n".join(f"- {r}" for r in requested)
    data = llm.ask_json(prompt, system=DESIGN_SYSTEM, effort="high", **llm_kw)
    agents = data.get("agents", []) if isinstance(data, dict) else data
    cleaned = [_clean_agent(a) for a in agents if isinstance(a, dict)]
    if not cleaned:
        raise llm.LLMError("Designer did not propose any agents.")
    return cleaned


def proposal_path(slug: str, base_dir: Path | None = None) -> Path:
    return (base_dir or BUSINESSES_DIR) / slug / "proposal.yaml"


def save_proposal(conn: sqlite3.Connection, slug: str, agents: list[dict[str, Any]], base_dir: Path | None = None) -> Path:
    path = proposal_path(slug, base_dir)
    write_yaml(path, {"agents": agents})
    db.log_action(conn, "factory", "agents_proposed", {"business": slug, "agents": [a["slug"] for a in agents]})
    return path


def load_proposal(slug: str, base_dir: Path | None = None) -> list[dict[str, Any]]:
    return yaml.safe_load(proposal_path(slug, base_dir).read_text(encoding="utf-8"))["agents"]


def approve(conn: sqlite3.Connection, slug: str, approved_slugs: list[str], base_dir: Path | None = None) -> list[dict[str, Any]]:
    """Mark the chosen agents as approved. Only approved agents will ever be generated."""
    agents = load_proposal(slug, base_dir)
    known = {a["slug"] for a in agents}
    unknown = set(approved_slugs) - known
    if unknown:
        raise ValueError(f"Not in the proposal: {', '.join(sorted(unknown))}")
    for a in agents:
        a["approved"] = a["slug"] in approved_slugs
    save_proposal(conn, slug, agents, base_dir)
    db.log_action(conn, "user", "agents_approved", {"business": slug, "agents": sorted(approved_slugs)})
    return [a for a in agents if a["approved"]]
