import io

from fastapi.testclient import TestClient
from openpyxl import Workbook

from factory import db, knowledge, site_app, telegram_bot as tb, tools, workflows


def test_save_text_and_prompt_block(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    bid = db.create_business(conn, "plov-house", "Plov House", "A café in Nukus.")
    assert knowledge.text(conn, bid) == "" and knowledge.prompt_block("") == ""
    knowledge.save(conn, bid, {"prices": "Plov — 35 000 so'm", "contacts": "+998 90 111 22 33", "faq": "", "rules": ""})
    t = knowledge.text(conn, slug="plov-house")
    assert "Plov — 35 000 so'm" in t and "+998 90 111 22 33" in t and "Frequently asked" not in t
    assert "true facts" in knowledge.prompt_block(t)
    knowledge.save(conn, bid, {"prices": "x" * 20000})
    assert len(knowledge.get(conn, bid)["prices"]) == knowledge.MAX_FIELD


def test_extract_xlsx_csv_txt():
    wb = Workbook()
    ws = wb.active
    ws.append(["Dish", "Price"])
    ws.append(["Plov", 35000])
    buf = io.BytesIO()
    wb.save(buf)
    assert knowledge.extract_file("menu.xlsx", buf.getvalue()) == "Dish | Price\nPlov | 35000"
    assert knowledge.extract_file("p.csv", "Плов;35000\nЧай,5000\n".encode("cp1251")).startswith("Плов")
    assert knowledge.extract_file("a.txt", "Salom".encode()) == "Salom"
    try:
        knowledge.extract_file("x.pdf", b"%PDF")
        raise AssertionError("pdf should be rejected")
    except ValueError:
        pass


def test_writer_uses_knowledge_and_keeps_real_phone(tmp_path, monkeypatch):
    conn = db.connect(tmp_path / "t.db")
    bid = db.create_business(conn, "plov-house", "Plov House", "A café in Nukus.")
    knowledge.save(conn, bid, {"prices": "Plov — 35 000 so'm", "contacts": "Call +998 90 111 22 33"})
    seen, saved = {}, {}
    def fake_ask(cfg, ctx, prompt, system):
        seen["prompt"] = prompt
        return "Plov 35 000 so'm. Order: +998 90 111 22 33"
    monkeypatch.setattr(workflows, "_ask_text", fake_ask)
    monkeypatch.setattr(workflows.tools, "execute", lambda name, args, ctx: (saved.update(args), None)[1])
    ctx = tools.ToolContext(conn=conn, agent_slug="menu-writer", business_slug="plov-house",
                            output_dir=tmp_path, run_id=1, provider="ollama")
    workflows.writer({"name": "Menu Writer", "library_key": "menu-writer", "brief": "Write the menu."}, ctx, "", lambda: None)
    assert "Plov — 35 000 so'm" in seen["prompt"] and "BUSINESS KNOWLEDGE" in seen["prompt"]
    assert "+998 90 111 22 33" in saved["content"]          # a phone from the knowledge is NOT stripped as invented


def test_telegram_draft_gets_knowledge(tmp_path, monkeypatch):
    conn = db.connect(tmp_path / "t.db")
    bid = db.create_business(conn, "plov-house", "Plov House", "A café in Nukus.")
    knowledge.save(conn, bid, {"prices": "Plov — 35 000 so'm"})
    captured = {}
    monkeypatch.setattr(tb.llm, "ask", lambda prompt, system="", **k: captured.update(system=system) or
                        tb.llm.LLMReply(text="Osh 35 000 so'm.", model="m", stop_reason="end_turn", input_tokens=1, output_tokens=1))
    reply = tb.draft_reply(conn.execute("SELECT * FROM businesses").fetchone(), "Osh qancha?", "uz",
                           kn=knowledge.text(conn, bid))
    assert "35 000" in captured["system"] and reply == "Osh 35 000 so'm."


def test_portal_saves_knowledge_and_xlsx_upload(tmp_path):
    client = TestClient(site_app.create_site(db_path=tmp_path / "t.db", files_root=tmp_path, run_in_thread=False,
                                             secret=b"k" * 32))
    client.post("/signup?lang=ru", data={"name": "A", "email": "a@example.com", "password": "longpassword", "plan": "trial"})
    client.post("/app/new/pack", data={"pack": "cafe", "name": "Plov House", "city": "Nukus"})
    page = client.get("/app/b/plov-house").text
    assert "Знания о бизнесе" in page and "пусто" in page
    wb = Workbook()
    wb.active.append(["Plov", "35000"])
    buf = io.BytesIO()
    wb.save(buf)
    r = client.post("/app/b/plov-house/knowledge",
                    data={"prices": "Чай — 5 000 сум", "faq": "", "contacts": "Нукус", "rules": "", "file_to": "prices"},
                    files={"file": ("menu.xlsx", buf.getvalue(),
                                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})
    assert "Сохранено" in r.text and "заполнено" in r.text
    conn = db.connect(tmp_path / "t.db")
    k = knowledge.get(conn, conn.execute("SELECT id FROM businesses").fetchone()[0])
    assert k["prices"] == "Чай — 5 000 сум\nPlov | 35000" and k["contacts"] == "Нукус"
    bad = client.post("/app/b/plov-house/knowledge", data={"prices": ""}, files={"file": ("x.pdf", b"%PDF", "application/pdf")})
    assert "не читается" in bad.text
