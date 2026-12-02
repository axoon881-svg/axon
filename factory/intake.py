"""Business intake: the user describes the business; the factory asks up to 5 clarifying questions."""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Any

import yaml

from . import db, llm
from .config import BUSINESSES_DIR

MAX_QUESTIONS = 5

INTAKE_SYSTEM = """You are the intake specialist of an "Agent Factory" that builds teams of AI agents
for small businesses (sales, lead research, customer replies, content, operations).

Given a business description and goals, ask the clarifying questions whose answers you most need
in order to design useful agents: target customers and regions, offer and pricing, channels,
languages, tone, volume, and anything that limits what the agents may do.
Ask at most 5 short, concrete questions. Skip anything the description already answers.
Return JSON: {"questions": ["...", "..."]}"""


def slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    if not slug:
        raise ValueError("Business name must contain at least one letter or digit.")
    return slug


def clarifying_questions(name: str, description: str, goals: str, language: str = "English", **llm_kw: Any) -> list[str]:
    prompt = f"Business name: {name}\nDescription: {description}\nGoals: {goals}"
    if language != "English":
        prompt += f"\n\nWrite the questions in {language}."
    data = llm.ask_json(prompt, system=INTAKE_SYSTEM, **llm_kw)
    questions = data.get("questions", []) if isinstance(data, dict) else data
    questions = [str(q).strip() for q in questions if str(q).strip()]
    return questions[:MAX_QUESTIONS]


def business_dir(slug: str) -> Path:
    return BUSINESSES_DIR / slug


def save_business(
    conn: sqlite3.Connection,
    name: str,
    description: str,
    goals: str,
    answers: list[dict[str, str]],
    base_dir: Path | None = None,
) -> dict[str, Any]:
    """Create the business in the database and write businesses/<slug>/business.yaml."""
    slug = slugify(name)
    folder = (base_dir or BUSINESSES_DIR) / slug
    folder.mkdir(parents=True, exist_ok=True)
    profile = {"name": name, "slug": slug, "description": description, "goals": goals, "clarifications": answers}
    from .safe_io import write_yaml

    write_yaml(folder / "business.yaml", profile)

    existing = conn.execute("SELECT id FROM businesses WHERE slug = ?", (slug,)).fetchone()
    if existing:
        conn.execute(
            "UPDATE businesses SET name = ?, description = ?, goals = ? WHERE id = ?",
            (name, description, goals, existing["id"]),
        )
        conn.commit()
        db.log_action(conn, "factory", "business_updated", {"slug": slug})
        profile["id"] = existing["id"]
    else:
        profile["id"] = db.create_business(conn, slug, name, description, goals)
    return profile


def load_business(slug: str, base_dir: Path | None = None) -> dict[str, Any]:
    path = (base_dir or BUSINESSES_DIR) / slug / "business.yaml"
    return yaml.safe_load(path.read_text(encoding="utf-8"))
