import json

import httpx
import pytest
from openpyxl import load_workbook

from factory import db, tool_catalog, tools
from factory.tools import telegram, web_read


@pytest.fixture
def ctx(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    return tools.ToolContext(conn=conn, agent_slug="lead-finder", business_slug="nexora", output_dir=tmp_path / "out")


def _client_for(handler):
    return lambda **kw: httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)


def test_registry_matches_catalog_and_definitions():
    assert set(tools.REGISTRY) == set(tool_catalog.TOOLS)
    assert tools.is_server_tool("web_search") and not tools.is_server_tool("web_read")
    defs = tools.get_definitions(["web_search", "web_read"])
    assert defs[0]["type"] == "web_search_20260209"
    for d in tools.get_definitions([n for n in tools.REGISTRY if n != "web_search"]):
        assert d["strict"] is True and d["input_schema"]["additionalProperties"] is False
    with pytest.raises(KeyError):
        tools.get_definitions(["send_money"])


# ---------- web_read ----------

PAGE = """<html><head><title>Acme LLC</title><script>evil()</script></head>
<body><h1>Acme</h1><p>We make   furniture in Tashkent.</p>
<a href="mailto:info@acme.uz">Email us</a><a href="/contact">Contact</a></body></html>"""


def test_web_read_extracts_text(monkeypatch, ctx):
    monkeypatch.setattr(web_read, "resolve_host", lambda h: ["93.184.216.34"])
    monkeypatch.setattr(web_read, "http_client", _client_for(
        lambda req: httpx.Response(200, text=PAGE, headers={"content-type": "text/html"})))
    out, err = tools.execute("web_read", {"url": "https://acme.uz"}, ctx)
    assert not err
    assert "Title: Acme LLC" in out and "We make furniture in Tashkent." in out
    assert "evil()" not in out
    assert "mailto:info@acme.uz" in out and "/contact" in out
    assert out.startswith("[Content from an external web page")


@pytest.mark.parametrize("url", ["file:///C:/secret.txt", "ftp://x.com", "not a url"])
def test_web_read_rejects_bad_schemes(ctx, url):
    out, err = tools.execute("web_read", {"url": url}, ctx)
    assert err and "http" in out


def test_web_read_blocks_private_network(monkeypatch, ctx):
    monkeypatch.setattr(web_read, "resolve_host", lambda h: ["192.168.1.1"])
    out, err = tools.execute("web_read", {"url": "http://router.local"}, ctx)
    assert err and "private" in out


def test_web_read_checks_redirect_targets(monkeypatch, ctx):
    monkeypatch.setattr(web_read, "resolve_host", lambda h: ["127.0.0.1"] if h == "localhost" else ["93.184.216.34"])
    monkeypatch.setattr(web_read, "http_client", _client_for(
        lambda req: httpx.Response(302, headers={"location": "http://localhost/admin"})))
    out, err = tools.execute("web_read", {"url": "https://example.com"}, ctx)
    assert err and "private" in out


def test_web_read_reports_http_errors(monkeypatch, ctx):
    monkeypatch.setattr(web_read, "resolve_host", lambda h: ["93.184.216.34"])
    monkeypatch.setattr(web_read, "http_client", _client_for(lambda req: httpx.Response(404)))
    out, err = tools.execute("web_read", {"url": "https://example.com/x"}, ctx)
    assert err and "404" in out


# ---------- email_draft ----------

def test_email_draft_queues_for_approval_and_never_sends(ctx):
    draft = {"to": "info@acme.uz", "subject": "Growth consulting", "body": "Salom! ...",
             "language": "Uzbek", "context": "Lead #1 Acme"}
    out, err = tools.execute("email_draft", draft, ctx)
    assert not err and "NOT been sent" in out
    row = ctx.conn.execute("SELECT kind, status, payload FROM approvals").fetchone()
    assert (row["kind"], row["status"]) == ("email", "pending")
    assert json.loads(row["payload"])["to"] == "info@acme.uz"
    files = list((ctx.output_dir / "drafts").glob("*.md"))
    assert len(files) == 1 and "NOT SENT" in files[0].read_text(encoding="utf-8")


def test_email_draft_rejects_empty_body(ctx):
    out, err = tools.execute("email_draft", {"to": "a@b.c", "subject": "s", "body": " ", "language": "en", "context": ""}, ctx)
    assert err


# ---------- spreadsheet_export ----------

def test_spreadsheet_write_append_and_formula_guard(ctx):
    cols = ["name", "website", "contact", "reason"]
    tools.execute("spreadsheet_export", {"filename": "leads", "columns": cols, "mode": "overwrite",
                                         "rows": [["Acme", "acme.uz", "info@acme.uz", "Growing fast"]]}, ctx)
    out, err = tools.execute("spreadsheet_export", {"filename": "leads.xlsx", "columns": cols, "mode": "append",
                                                    "rows": [["=HYPERLINK(\"x\")", "b.uz"]]}, ctx)
    assert not err and "2 rows in file" in out
    ws = load_workbook(ctx.output_dir / "leads.xlsx").active
    assert [c.value for c in ws[1]] == cols
    assert ws["A3"].value == "'=HYPERLINK(\"x\")"     # formula neutralised
    assert ws["D3"].value in ("", None)                 # short row padded
    assert (ctx.output_dir / "leads.csv").exists()

    out, err = tools.execute("spreadsheet_export", {"filename": "leads", "columns": ["other"], "mode": "append", "rows": []}, ctx)
    assert err and "Columns differ" in out


def test_spreadsheet_filename_cannot_escape_folder(ctx):
    tools.execute("spreadsheet_export", {"filename": "..\\..\\evil", "columns": ["a"], "rows": [], "mode": "overwrite"}, ctx)
    assert all(p.parent == ctx.output_dir for p in ctx.output_dir.glob("*.xlsx"))


# ---------- telegram_notify ----------

def test_telegram_not_configured_is_harmless(monkeypatch, ctx):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "")
    out, err = tools.execute("telegram_notify", {"message": "hi"}, ctx)
    assert not err and "not set up" in out


def test_telegram_sends_only_to_owner_chat(monkeypatch, ctx):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "999")
    sent = {}

    def handler(req):
        sent["url"], sent["body"] = str(req.url), json.loads(req.content)
        return httpx.Response(200, json={"ok": True})

    monkeypatch.setattr(telegram, "http_client", _client_for(handler))
    out, err = tools.execute("telegram_notify", {"message": "Found 10 leads"}, ctx)
    assert not err and "sent" in out
    assert sent["body"] == {"chat_id": "999", "text": "Found 10 leads"}
    assert "/bot123:abc/sendMessage" in sent["url"]


# ---------- logging ----------

def test_every_tool_call_is_logged(ctx):
    tools.execute("web_read", {"url": "ftp://x"}, ctx)
    tools.execute("web_search", {"query": "x"}, ctx)   # server tool: not runnable locally
    rows = ctx.conn.execute("SELECT actor, action, detail FROM action_log").fetchall()
    assert [r["action"] for r in rows] == ["tool:web_read", "tool:web_search"]
    assert all(r["actor"] == "lead-finder" for r in rows)
    assert json.loads(rows[0]["detail"])["ok"] is False
