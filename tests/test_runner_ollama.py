import pytest
import yaml

from factory import db, designer, generator, intake, llm, runner, tools
from factory.tools import web_search


class ScriptedOllama:
    """Fake Ollama /api/chat: returns scripted replies and records what it was sent."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def __call__(self, messages, tools=None, model=None, http=None):
        self.calls.append({"messages": [dict(m) for m in messages], "tools": tools, "model": model})
        return self.replies.pop(0)


def reply(content="", tool_calls=None):
    msg = {"role": "assistant", "content": content}
    if tool_calls:
        msg["tool_calls"] = tool_calls
    return {"model": "qwen3:4b", "message": msg, "prompt_eval_count": 100, "eval_count": 20}


def call(name, args):
    return {"function": {"name": name, "arguments": args}}


@pytest.fixture
def agent(tmp_path, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "")
    monkeypatch.setenv("PROVIDER", "ollama")
    conn = db.connect(tmp_path / "t.db")
    intake.save_business(conn, "Nexora", "Consulting", "Clients", [], base_dir=tmp_path)
    designer.save_proposal(conn, "nexora", [{
        "name": "Lead Finder", "slug": "lead-finder", "role": "Finds leads", "instructions": "Find SMBs.",
        "tools": ["web_search", "spreadsheet_export"], "schedule": "manual", "outputs": "leads.xlsx",
        "approved": False}], base_dir=tmp_path)
    designer.approve(conn, "nexora", ["lead-finder"], base_dir=tmp_path)
    cfg_path = generator.generate(conn, "nexora", base_dir=tmp_path)[0]
    cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    cfg["output_dir"] = str(tmp_path / "out")
    cfg_path.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")
    return conn, cfg_path, tmp_path / "out"


def test_ollama_run_uses_local_search_and_tools(agent, monkeypatch):
    conn, cfg_path, out = agent
    searched = []
    monkeypatch.setattr(web_search, "handle_local", lambda inp, ctx: searched.append(inp["query"]) or "1. Acme\n   https://acme.uz\n")
    # Registry captured the function at import time: point it at the patched one.
    monkeypatch.setitem(tools.REGISTRY, "web_search", tools.REGISTRY["web_search"].__class__(
        "web_search", web_search.DEFINITION, None, web_search.LOCAL_DEFINITION, web_search.handle_local))
    fake = ScriptedOllama([
        reply(tool_calls=[call("web_search", {"query": "SME Tashkent"})]),
        reply(tool_calls=[call("spreadsheet_export", '{"filename": "leads", "columns": ["name", "website"], '
                                                     '"rows": "[[\\"Acme\\", \\"acme.uz\\"]]", "mode": "overwrite"}')]),
        reply("<think>done</think>Found 1 lead: Acme."),
    ])
    monkeypatch.setattr(llm, "ollama_chat", fake)

    result = runner.run_agent(cfg_path, conn=conn)
    assert result["status"] == "done" and result["summary"] == "Found 1 lead: Acme."
    assert searched == ["SME Tashkent"]
    assert (out / "leads.xlsx").exists()                                  # JSON-string args were accepted
    first = fake.calls[0]
    assert first["messages"][0]["role"] == "system" and "never send emails" in first["messages"][0]["content"]
    assert {t["function"]["name"] for t in first["tools"]} == {"web_search", "spreadsheet_export"}
    assert all(t["type"] == "function" for t in first["tools"])
    tool_msgs = [m for m in fake.calls[2]["messages"] if m["role"] == "tool"]
    assert [m["tool_name"] for m in tool_msgs] == ["web_search", "spreadsheet_export"]
    provider_log = conn.execute("SELECT detail FROM action_log WHERE action = 'run_provider'").fetchone()[0]
    assert '"ollama"' in provider_log


def test_tool_call_written_as_text_is_rescued(agent, monkeypatch):
    conn, cfg_path, out = agent
    fake = ScriptedOllama([
        reply('{"name": "spreadsheet_export", "arguments": {"filename": "leads", "columns": ["name"], '
              '"rows": [["Acme"]], "mode": "overwrite"}}'),
        reply("Saved."),
    ])
    monkeypatch.setattr(llm, "ollama_chat", fake)
    assert runner.run_agent(cfg_path, conn=conn)["status"] == "done"
    assert (out / "leads.xlsx").exists()


def test_unknown_tool_is_reported_not_run(agent, monkeypatch):
    conn, cfg_path, _ = agent
    fake = ScriptedOllama([reply(tool_calls=[call("email_draft", {"to": "x"})]), reply("ok")])
    monkeypatch.setattr(llm, "ollama_chat", fake)
    runner.run_agent(cfg_path, conn=conn)
    tool_msg = [m for m in fake.calls[1]["messages"] if m["role"] == "tool"][0]
    assert "unknown tool" in tool_msg["content"]
    assert conn.execute("SELECT COUNT(*) FROM approvals").fetchone()[0] == 0   # no draft created


def test_ollama_down_fails_run_cleanly(agent, monkeypatch):
    conn, cfg_path, _ = agent
    def down(*a, **k):
        raise llm.LLMError("Ollama is not running at http://localhost:11434.")
    monkeypatch.setattr(llm, "ollama_chat", down)
    result = runner.run_agent(cfg_path, conn=conn)
    assert result["status"] == "failed" and "Ollama is not running" in result["summary"]
    assert conn.execute("SELECT status FROM agents").fetchone()[0] == "stopped"


def test_local_search_parses_duckduckgo(monkeypatch):
    import httpx
    html = """<div class="result"><a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Facme.uz%2F">Acme <b>LLC</b></a>
    <a class="result__snippet">Furniture   maker in Tashkent</a></div>
    <div class="result result--ad"><a class="result__a" href="https://ads.example">Ad</a></div>"""
    monkeypatch.setattr(web_search, "http_client", lambda: httpx.Client(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, text=html))))
    out = web_search.handle_local({"query": "furniture Tashkent"}, None)
    assert "1. Acme LLC\n   https://acme.uz/\n   Furniture maker in Tashkent" in out
    assert "ads.example" not in out


def test_server_search_not_available_to_claude_ctx_locally(tmp_path):
    ctx = tools.ToolContext(conn=db.connect(tmp_path / "t.db"), agent_slug="a", business_slug="b", output_dir=tmp_path)
    out, err = tools.execute("web_search", {"query": "x"}, ctx)        # anthropic ctx: server tool only
    assert err
