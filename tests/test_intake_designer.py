import pytest

from factory import db, designer, intake, llm


def _fake_ask_json(reply):
    def fake(prompt, system="", **kw):
        fake.calls.append({"prompt": prompt, "system": system, **kw})
        return reply
    fake.calls = []
    return fake


def test_slugify():
    assert intake.slugify("Nexora Global!") == "nexora-global"
    with pytest.raises(ValueError):
        intake.slugify("!!!")


def test_questions_capped_at_five(monkeypatch):
    monkeypatch.setattr(llm, "ask_json", _fake_ask_json({"questions": [f"Q{i}?" for i in range(8)] + [""]}))
    qs = intake.clarifying_questions("Nexora", "Consulting", "Find clients")
    assert qs == ["Q0?", "Q1?", "Q2?", "Q3?", "Q4?"]


def test_save_business_writes_yaml_and_db(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    p = intake.save_business(conn, "Nexora", "Consulting", "Clients", [{"question": "Where?", "answer": "Central Asia"}], base_dir=tmp_path)
    assert (tmp_path / "nexora" / "business.yaml").exists()
    assert intake.load_business("nexora", base_dir=tmp_path)["clarifications"][0]["answer"] == "Central Asia"
    # Saving again updates instead of failing on the unique slug.
    p2 = intake.save_business(conn, "Nexora", "Consulting v2", "Clients", [], base_dir=tmp_path)
    assert p2["id"] == p["id"]


def test_propose_cleans_tools_and_requires_approval(monkeypatch, tmp_path):
    fake = _fake_ask_json({"agents": [
        {"name": "Lead Finder", "role": "Finds leads", "tools": ["web_search", "send_email", "spreadsheet_export"], "schedule": "Daily"},
        {"name": "Market Researcher", "role": "Trends", "tools": ["web_search"], "schedule": "hourly"},
    ]})
    monkeypatch.setattr(llm, "ask_json", fake)
    conn = db.connect(tmp_path / "t.db")

    agents = designer.propose_agents({"name": "Nexora"}, requested=["Lead Finder: finds clients"])
    assert "Lead Finder: finds clients" in fake.calls[0]["prompt"]
    assert agents[0]["tools"] == ["web_search", "spreadsheet_export"]  # unknown tool dropped
    assert agents[0]["schedule"] == "daily"
    assert agents[1]["schedule"] == "manual"                          # invalid schedule -> manual
    assert not any(a["approved"] for a in agents)                     # nothing approved by default

    designer.save_proposal(conn, "nexora", agents, base_dir=tmp_path)
    approved = designer.approve(conn, "nexora", ["lead-finder"], base_dir=tmp_path)
    assert [a["slug"] for a in approved] == ["lead-finder"]
    saved = designer.load_proposal("nexora", base_dir=tmp_path)
    assert [a["approved"] for a in saved] == [True, False]

    with pytest.raises(ValueError):
        designer.approve(conn, "nexora", ["ghost-agent"], base_dir=tmp_path)


def test_prompts_forbid_sending():
    assert "DRAFT" in designer.DESIGN_SYSTEM and "Never send" in designer.DESIGN_SYSTEM
