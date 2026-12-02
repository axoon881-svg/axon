import py_compile

import pytest
import yaml

from factory import db, designer, generator, intake


def _setup(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    intake.save_business(
        conn, "Nexora", "Global consulting", "Find SMB clients",
        [{"question": "Which regions?", "answer": "Central Asia and Turkey"}], base_dir=tmp_path,
    )
    agents = [
        {"name": "Lead Finder", "slug": "lead-finder", "role": "Finds leads", "instructions": "Search for SMBs.",
         "tools": ["web_search", "spreadsheet_export"], "schedule": "daily", "outputs": "leads.xlsx", "approved": False},
        {"name": "Market Researcher", "slug": "market-researcher", "role": "Trends", "instructions": "Weekly scan.",
         "tools": ["web_search"], "schedule": "weekly", "outputs": "report.md", "approved": False},
    ]
    designer.save_proposal(conn, "nexora", agents, base_dir=tmp_path)
    return conn


def test_refuses_without_approval(tmp_path):
    conn = _setup(tmp_path)
    with pytest.raises(ValueError, match="No approved agents"):
        generator.generate(conn, "nexora", base_dir=tmp_path)


def test_generates_only_approved_agents(tmp_path):
    conn = _setup(tmp_path)
    designer.approve(conn, "nexora", ["lead-finder"], base_dir=tmp_path)
    paths = generator.generate(conn, "nexora", base_dir=tmp_path)

    agent_dir = tmp_path / "nexora" / "agents" / "lead-finder"
    assert paths == [agent_dir / "agent.yaml"]
    assert not (tmp_path / "nexora" / "agents" / "market-researcher").exists()

    cfg = yaml.safe_load((agent_dir / "agent.yaml").read_text(encoding="utf-8"))
    assert cfg["tools"] == ["web_search", "spreadsheet_export"]
    assert cfg["business"] == "nexora"
    assert "Central Asia and Turkey" in cfg["system_prompt"]       # clarifications reach the agent
    assert "never send emails" in cfg["system_prompt"]             # safety rules always included
    py_compile.compile(str(agent_dir / "run.py"), doraise=True)    # runner file is valid Python

    rows = conn.execute("SELECT slug, config_path FROM agents").fetchall()
    assert [r["slug"] for r in rows] == ["lead-finder"]


def test_regenerate_updates_instead_of_duplicating(tmp_path):
    conn = _setup(tmp_path)
    designer.approve(conn, "nexora", ["lead-finder", "market-researcher"], base_dir=tmp_path)
    generator.generate(conn, "nexora", base_dir=tmp_path)
    generator.generate(conn, "nexora", base_dir=tmp_path)
    assert conn.execute("SELECT COUNT(*) FROM agents").fetchone()[0] == 2
    actions = [r[0] for r in conn.execute("SELECT action FROM action_log")]
    assert actions.count("agent_created") == 2 and actions.count("agent_regenerated") == 2
