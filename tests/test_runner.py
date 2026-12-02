import json
from types import SimpleNamespace as NS

import pytest
import yaml

from factory import db, designer, generator, intake, runner


class ScriptedClaude:
    """Fake Claude that replies with a fixed script of responses and records what it was sent."""

    def __init__(self, script, on_call=None):
        self.script = list(script)
        self.calls = []
        self.on_call = on_call
        self.beta = NS(messages=NS(create=self._create))

    def _create(self, **kw):
        self.calls.append({**kw, "messages": list(kw["messages"])})
        if self.on_call:
            self.on_call(len(self.calls))
        return self.script.pop(0)


def text(t):
    return NS(type="text", text=t)


def tool_use(id_, name, inp):
    return NS(type="tool_use", id=id_, name=name, input=inp)


def resp(*content, stop="end_turn"):
    return NS(content=list(content), stop_reason=stop, model="claude-opus-5-5",
              usage=NS(input_tokens=100, output_tokens=50))


@pytest.fixture
def agent(tmp_path, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "")
    monkeypatch.setenv("PROVIDER", "anthropic")  # these tests drive the Claude loop with a fake client
    conn = db.connect(tmp_path / "t.db")
    intake.save_business(conn, "Nexora", "Consulting", "Clients", [], base_dir=tmp_path)
    designer.save_proposal(conn, "nexora", [{
        "name": "Lead Finder", "slug": "lead-finder", "role": "Finds leads", "instructions": "Find SMBs.",
        "tools": ["web_search", "spreadsheet_export", "email_draft"], "schedule": "manual",
        "outputs": "leads.xlsx", "approved": False}], base_dir=tmp_path)
    designer.approve(conn, "nexora", ["lead-finder"], base_dir=tmp_path)
    cfg_path = generator.generate(conn, "nexora", base_dir=tmp_path)[0]
    cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    cfg["output_dir"] = str(tmp_path / "out")
    cfg_path.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")
    return conn, cfg_path, tmp_path / "out"


def test_full_run_with_tools(agent):
    conn, cfg_path, out = agent
    claude = ScriptedClaude([
        resp(text("Searching..."), NS(type="server_tool_use", id="s1", name="web_search", input={"query": "x"}),
             NS(type="web_search_tool_result", tool_use_id="s1", content=[]),
             tool_use("t1", "spreadsheet_export", {"filename": "leads", "columns": ["name", "website"],
                                                   "rows": [["Acme", "acme.uz"]], "mode": "overwrite"}),
             tool_use("t2", "email_draft", {"to": "info@acme.uz", "subject": "Hi", "body": "Hello",
                                            "language": "English", "context": "Acme"}),
             stop="tool_use"),
        resp(text("Found 1 lead and drafted 1 email.")),
    ])
    result = runner.run_agent(cfg_path, conn=conn, client=claude)

    assert result["status"] == "done"
    assert result["summary"] == "Found 1 lead and drafted 1 email."
    # Server-tool blocks are passed back untouched; both local results go back in ONE user message.
    second = claude.calls[1]["messages"]
    assert second[1]["role"] == "assistant" and len(second[1]["content"]) == 5
    results = second[2]["content"]
    assert [r["tool_use_id"] for r in results] == ["t1", "t2"]
    assert not any(r["is_error"] for r in results)
    # web_search is sent as the server tool, with fallbacks on.
    assert claude.calls[0]["tools"][0]["type"] == "web_search_20260209"
    assert claude.calls[0]["fallbacks"] == "default"

    assert (out / "leads.xlsx").exists() and list(out.glob("report-*.md"))
    run = conn.execute("SELECT status, finished_at FROM runs").fetchone()
    assert run["status"] == "done" and run["finished_at"]
    kinds = sorted(r[0] for r in conn.execute("SELECT kind FROM outputs"))
    assert "spreadsheet" in kinds and "report" in kinds and "draft" in kinds
    assert conn.execute("SELECT status FROM approvals").fetchone()[0] == "pending"   # drafted, not sent
    assert conn.execute("SELECT status FROM agents").fetchone()[0] == "stopped"
    actions = [r[0] for r in conn.execute("SELECT action FROM action_log")]
    assert actions.count("model_turn") == 2 and "tool:spreadsheet_export" in actions and "run_finished" in actions


def test_pause_turn_is_resent(agent):
    conn, cfg_path, _ = agent
    claude = ScriptedClaude([resp(text("..."), stop="pause_turn"), resp(text("Done."))])
    assert runner.run_agent(cfg_path, conn=conn, client=claude)["status"] == "done"
    assert len(claude.calls) == 2 and claude.calls[1]["messages"][-1]["role"] == "assistant"


def test_cut_off_tool_call_is_not_run(agent):
    conn, cfg_path, out = agent
    claude = ScriptedClaude([
        resp(tool_use("t1", "spreadsheet_export", {"filename": "leads"}), stop="max_tokens"),
        resp(text("Done.")),
    ])
    runner.run_agent(cfg_path, conn=conn, client=claude)
    follow = claude.calls[1]["messages"][-1]["content"]
    assert follow[0]["tool_use_id"] == "t1" and follow[0]["is_error"]
    assert not (out / "leads.xlsx").exists()


def test_turn_limit_fails_run_cleanly(agent):
    conn, cfg_path, _ = agent
    cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    cfg["max_turns"] = 2
    cfg_path.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    loop = lambda i: resp(tool_use(f"t{i}", "web_read", {"url": "ftp://x"}), stop="tool_use")
    result = runner.run_agent(cfg_path, conn=conn, client=ScriptedClaude([loop(1), loop(2)]))
    assert result["status"] == "failed" and "2 turns" in result["summary"]
    assert conn.execute("SELECT status FROM agents").fetchone()[0] == "stopped"


def test_refusal_fails_run(agent):
    conn, cfg_path, _ = agent
    result = runner.run_agent(cfg_path, conn=conn, client=ScriptedClaude([resp(stop="refusal")]))
    assert result["status"] == "failed" and "declined" in result["summary"]


def test_stop_request_stops_between_turns(agent):
    conn, cfg_path, _ = agent
    agent_id = conn.execute("SELECT id FROM agents").fetchone()[0]
    claude = ScriptedClaude(
        [resp(tool_use("t1", "web_read", {"url": "ftp://x"}), stop="tool_use"), resp(text("never reached"))],
        on_call=lambda n: runner.request_stop(conn, agent_id) if n == 1 else None,
    )
    result = runner.run_agent(cfg_path, conn=conn, client=claude)
    assert result["status"] == "stopped" and len(claude.calls) == 1


def test_cannot_start_twice(agent):
    conn, cfg_path, _ = agent
    conn.execute("UPDATE agents SET status = 'running'")
    conn.commit()
    with pytest.raises(ValueError, match="already running"):
        runner.run_agent(cfg_path, conn=conn, client=ScriptedClaude([]))
