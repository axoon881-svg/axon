"""Propose agents from the library for a client's request ("I need someone to answer Instagram questions...").

The local model picks the library agents that fit and says why in one line each. If the model is
unavailable or answers badly, keyword matching decides. Either way the client approves before anything is built.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

from . import llm
from .designer import _clean_agent
from .intake import slugify
from .templates import EXTRA_KEYS

LIBRARY_PATH = Path(__file__).resolve().parent / "templates" / "library.yaml"
CATALOG_PATH = Path(__file__).resolve().parent / "templates" / "catalog.yaml"
LANGS = ("en", "ru", "kk", "uz")
CORE_CATEGORY = {"lead-finder": "sales", "outreach-writer": "sales", "ai-operator": "support",
                 "smm-planner": "marketing", "market-researcher": "marketing"}
_cache: dict[str, Any] = {}


def _catalog() -> dict[str, Any]:
    mtime = CATALOG_PATH.stat().st_mtime
    if _cache.get("mtime") != mtime:
        _cache.update(mtime=mtime, data=yaml.safe_load(CATALOG_PATH.read_text(encoding="utf-8")))
    return _cache["data"]


def _from_catalog(e: dict[str, Any]) -> dict[str, Any]:
    research = e.get("w") == "researcher"
    return {
        "key": e["k"], "name": e["n"][0], "role": e["r"][0], "category": e["c"],
        "schedule": e.get("s", "manual"), "workflow": e.get("w", "writer"), "brief": e["b"], "instructions": e["b"],
        "tools": ["web_search", "web_read", "save_document"] if research else ["save_document"],
        "outputs": f"documents/{e['k']}-<date>.md", "i18n": dict(zip(LANGS, zip(e["n"], e["r"]))),
        "ollama_model": e.get("m", "gemma3:4b"),  # tested: much cleaner Russian/Uzbek/Kazakh than the 3B default
    }


def load_library() -> list[dict[str, Any]]:
    """The 5 core agents (hand-built workflows) followed by the catalog agents (shared writer/researcher engines)."""
    core = yaml.safe_load(LIBRARY_PATH.read_text(encoding="utf-8"))["agents"]
    for a in core:
        a.setdefault("category", CORE_CATEGORY.get(a["key"], "operations"))
    return core + [_from_catalog(e) for e in _catalog()["agents"]]


def categories(lang: str = "en") -> list[tuple[str, str]]:
    i = LANGS.index(lang) if lang in LANGS else 0
    return [(k, v[i]) for k, v in _catalog()["categories"].items()]


def agent_text(key_or_slug: str, lang: str) -> dict[str, str]:
    """Name and role of a catalog agent in the visitor's language ({} for core agents: those live in site/i18n)."""
    if "by_id" not in _cache or _cache.get("by_id_mtime") != _cache.get("mtime"):
        _catalog()
        by_id = {}
        for e in _cache["data"]["agents"]:
            by_id[e["k"]] = e
            by_id[slugify(e["n"][0])] = e
        _cache.update(by_id=by_id, by_id_mtime=_cache["mtime"])
    e = _cache["by_id"].get(key_or_slug)
    if not e:
        return {}
    i = LANGS.index(lang) if lang in LANGS else 0
    return {"name": e["n"][i], "role": e["r"][i], "category": e["c"]}


PACKS_PATH = Path(__file__).resolve().parent / "templates" / "packs.yaml"


def load_packs(lang: str = "en") -> list[dict[str, Any]]:
    """Industry templates with name/description in the visitor's language."""
    i = LANGS.index(lang) if lang in LANGS else 0
    packs = yaml.safe_load(PACKS_PATH.read_text(encoding="utf-8"))["packs"]
    return [dict(p, name=p["n"][i], blurb=p["d"][i]) for p in packs]


def pack_agents(pack: dict[str, Any]) -> list[dict[str, Any]]:
    """The pack's agents as approved-ready proposal entries, in the pack's priority order."""
    by_key = {a["key"]: a for a in load_library()}
    return [dict(_to_agent(by_key[k], ""), recommended=True) for k in pack["agents"] if k in by_key]


def _stems(text: str) -> set[str]:
    return {w[:5] for w in re.findall(r"\w+", text.lower()) if len(w) >= 3}


def shortlist(request: str, library: list[dict[str, Any]], n: int = 25) -> list[dict[str, Any]]:
    """The agents whose names/roles (in any language) best match the request; core agents always included."""
    want = _stems(request)
    cat_words = {k: " ".join(v) for k, v in _catalog()["categories"].items()}
    scored = []
    for a in library:
        hay = " ".join([a["key"].replace("-", " "), a["name"], a["role"], " ".join(a.get("keywords", [])),
                        cat_words.get(a.get("category", ""), "")]
                       + [f"{nm} {rl}" for nm, rl in a.get("i18n", {}).values()])
        scored.append((len(want & _stems(hay)), a))
    core = [a for s, a in scored if a["key"] in CORE_CATEGORY]
    rest = [a for s, a in sorted(scored, key=lambda t: -t[0]) if a["key"] not in CORE_CATEGORY and s > 0]
    return core + rest[: max(0, n - len(core))]


def _to_agent(item: dict[str, Any], why: str = "") -> dict[str, Any]:
    agent = _clean_agent(item)
    for key in EXTRA_KEYS:
        if key in item:
            agent[key] = item[key]
    agent["why"] = why
    agent["library_key"] = item["key"]
    agent["category"] = item.get("category", "operations")
    return agent


def keyword_pick(request: str, library: list[dict[str, Any]]) -> list[str]:
    text = request.lower()
    return [a["key"] for a in library if any(k in text for k in a.get("keywords", []))]


def good_reason(text: str) -> bool:
    """Reject broken model output: too short/long, or one word repeated over and over."""
    text = (text or "").strip()
    if not 12 <= len(text) <= 260:
        return False
    words = re.findall(r"\w+", text.lower())
    return len(words) >= 3 and len(set(words)) / len(words) >= 0.5


def propose(profile: dict[str, Any], request: str, language: str = "English", **llm_kw: Any) -> list[dict[str, Any]]:
    """Return library agents for this request, recommended ones first; each has 'recommended' and 'why'."""
    library = load_library()
    menu_agents = shortlist(f"{request} {profile.get('description', '')}", library)
    keys = {a["key"] for a in menu_agents}
    picks: dict[str, str] = {}
    try:
        menu = "\n".join(f"- {a['key']}: {a['role']}" for a in menu_agents)
        data = llm.ask_json(
            f"Business: {profile.get('name')}: {profile.get('description', '')}\nWhat the owner asked for: {request}\n"
            f"Owner's answers: {profile.get('clarifications', [])}\n\nAvailable agents:\n{menu}\n\n"
            "Pick the agents that clearly help with what the owner asked for (1-4). For each, one short sentence why, "
            f'specific to this business, written in {language}. Return {{"agents": [{{"key": "...", "why": "..."}}]}}.',
            system="You recommend AI agents to small business owners. Only pick from the list.", **llm_kw)
        for item in data.get("agents", []) if isinstance(data, dict) else []:
            if isinstance(item, dict) and item.get("key") in keys:
                why = str(item.get("why", "")).strip()
                picks[item["key"]] = why if good_reason(why) else ""   # better no reason than a broken one
    except llm.LLMError:
        pass
    if not picks:  # keywords are only a backup for when the model gives no usable answer
        for key in keyword_pick(request, library):
            picks.setdefault(key, "Matches what you asked for.")
    if not picks:
        picks = {"lead-finder": "A good first step for most businesses: find who to sell to.",
                 "ai-operator": "Answers customer questions so you never miss one."}
    by_key = {a["key"]: a for a in library}
    out = [dict(_to_agent(by_key[k], why), recommended=True) for k, why in picks.items()]   # model's priority order
    out += [dict(_to_agent(a), recommended=False) for a in library if a["key"] not in picks]
    return out


def limit_recommended(agents: list[dict[str, Any]], max_ticked: int) -> list[dict[str, Any]]:
    """Pre-tick only as many recommended agents as the plan allows (the rest stay visible with their reason)."""
    ticked = 0
    for a in agents:
        if a.get("recommended"):
            a["recommended"] = ticked < max_ticked
            ticked += 1
    return agents
