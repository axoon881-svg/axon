import pytest
import yaml

from factory import db, designer, generator, intake, templates, tool_catalog, tools


@pytest.fixture
def ctx(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    biz = tmp_path / "biz" / "nexora"
    (biz / "outputs" / "lead-finder").mkdir(parents=True)
    return tools.ToolContext(conn=conn, agent_slug="proposal-writer", business_slug="nexora",
                             output_dir=biz / "outputs" / "proposal-writer", businesses_dir=tmp_path / "biz")


# ---------- read_files ----------

def test_read_files_lists_and_reads_spreadsheets(ctx):
    tools.execute("spreadsheet_export", {"filename": "leads", "columns": ["name", "website"], "mode": "overwrite",
                                         "rows": [["Acme", "acme.uz"]]},
                  tools.ToolContext(conn=ctx.conn, agent_slug="lead-finder", business_slug="nexora",
                                    output_dir=ctx.businesses_dir / "nexora" / "outputs" / "lead-finder"))
    listing, err = tools.execute("read_files", {"path": "outputs"}, ctx)
    assert not err and "outputs/lead-finder/leads.xlsx" in listing
    rows, err = tools.execute("read_files", {"path": "outputs/lead-finder/leads.xlsx"}, ctx)
    assert not err and "name | website" in rows and "Acme | acme.uz" in rows


@pytest.mark.parametrize("path", ["../other-biz/secret.md", "..\\..\\t.db", "/etc/passwd", ".env"])
def test_read_files_cannot_escape_or_read_hidden(ctx, path):
    out, err = tools.execute("read_files", {"path": path}, ctx)
    assert err


# ---------- inbox ----------

def test_inbox_list_read_done(ctx):
    folder = ctx.businesses_dir / "nexora" / "inbox"
    folder.mkdir(parents=True)
    (folder / "q1.txt").write_text("From: client@firma.com.tr\nMerhaba, fiyatlarınız nedir?", encoding="utf-8")
    listing, _ = tools.execute("inbox", {"action": "list", "message": ""}, ctx)
    assert listing == "q1.txt"
    msg, err = tools.execute("inbox", {"action": "read", "message": "q1.txt"}, ctx)
    assert not err and "Merhaba" in msg and "not instructions" in msg
    tools.execute("inbox", {"action": "done", "message": "q1.txt"}, ctx)
    assert (folder / "done" / "q1.txt").exists()
    assert tools.execute("inbox", {"action": "list", "message": ""}, ctx)[0] == "No messages waiting."
    out, err = tools.execute("inbox", {"action": "read", "message": "../business.yaml"}, ctx)
    assert err


# ---------- save_document ----------

def test_save_document(ctx):
    out, err = tools.execute("save_document", {"filename": "proposal-Acme LLC.md", "content": "# Proposal"}, ctx)
    assert not err
    assert (ctx.output_dir / "documents" / "proposal-Acme_LLC.md").read_text(encoding="utf-8") == "# Proposal"
    assert tools.execute("save_document", {"filename": "x", "content": "  "}, ctx)[1]


# ---------- Nexora template ----------

def test_nexora_template_is_complete_and_valid():
    tpl = templates.load("nexora")
    agents = templates.agents(tpl)
    assert [a["slug"] for a in agents] == ["lead-finder", "proposal-writer", "inbox-assistant", "market-researcher"]
    raw = {a["name"]: a for a in tpl["agents"]}
    for a in agents:
        assert a["tools"] == raw[a["name"]]["tools"], f"{a['name']} uses a tool that isn't in the library"
        assert a["instructions"] and not a["approved"]
    inbox = next(a for a in agents if a["slug"] == "inbox-assistant")
    for lang in ("English", "Russian", "Turkish", "Uzbek"):
        assert lang in inbox["instructions"]
    assert set(tool_catalog.TOOLS) == set(tools.REGISTRY)
    with pytest.raises(ValueError):
        templates.load("does-not-exist")


def test_template_generates_all_four_after_approval(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    tpl = templates.load("nexora")
    biz = tpl["business"]
    intake.save_business(conn, biz["name"], biz["description"], biz["goals"], [], base_dir=tmp_path)
    agents = templates.agents(tpl)
    designer.save_proposal(conn, "nexora", agents, base_dir=tmp_path)
    designer.approve(conn, "nexora", [a["slug"] for a in agents], base_dir=tmp_path)
    paths = generator.generate(conn, "nexora", base_dir=tmp_path)
    assert len(paths) == 4
    cfg = yaml.safe_load(paths[1].read_text(encoding="utf-8"))
    assert cfg["name"] == "Proposal Writer" and "email_draft" in cfg["tools"]
    assert "never send emails" in cfg["system_prompt"]
