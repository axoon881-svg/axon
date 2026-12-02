import pytest
from openpyxl import load_workbook

from factory import db, llm, tools, workflows
from factory.tools import web_search

PAGES = {
    "https://acme-school.uz/": "Title: Acme Language School\nWe teach English in Tashkent. Write to info@acme-school.uz\n"
                               "Contact/about links:\nContact -> /contact",
    "https://bright-homes.ae/": "Title: Bright Homes Real Estate\nBoutique agency in Dubai.\nContact/about links:\nContact us -> /contact",
    "https://bright-homes.ae/contact": "Call us or email sales@bright-homes.ae",
    "https://bigcorp.com/": "Title: BigCorp Global\nFortune 500 company.",
}


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    conn = db.connect(tmp_path / "t.db")
    biz = tmp_path / "biz" / "nexora"
    out = biz / "outputs" / "lead-finder"
    out.mkdir(parents=True)
    c = tools.ToolContext(conn=conn, agent_slug="lead-finder", business_slug="nexora", output_dir=out,
                          businesses_dir=tmp_path / "biz", provider="ollama", run_id=None)

    def fake_read(inp, ctx):
        if inp["url"] not in PAGES:
            raise tools.ToolError("404")
        return PAGES[inp["url"]]

    T = tools.REGISTRY["web_read"].__class__
    monkeypatch.setitem(tools.REGISTRY, "web_read", T("web_read", {}, fake_read))
    return c


CFG = {"slug": "lead-finder", "system_prompt": "About the business: Consulting.\nOwner's clarifications:\n- Countries -> UZ, UAE\n\nRest",
       "target_leads": 10, "search_queries": ["language school Tashkent", "real estate Dubai"]}


def test_lead_finder_filters_judges_and_saves(ctx, monkeypatch):
    results = {
        "language school Tashkent": [
            {"title": "Acme Language School", "url": "https://acme-school.uz/courses", "snippet": "English courses"},
            {"title": "Top 10 schools list", "url": "https://goldenpages.uz/schools", "snippet": "directory"},   # skipped
            {"title": "BigCorp", "url": "https://bigcorp.com/", "snippet": "global"},
        ],
        "real estate Dubai": [
            {"title": "Bright Homes", "url": "https://bright-homes.ae/", "snippet": "agency"},
            {"title": "Acme again", "url": "https://www.acme-school.uz/", "snippet": "dup"},                      # same domain
        ],
    }
    monkeypatch.setattr(web_search, "search", lambda q, max_results=8: results[q])

    def judge(prompt, system="", **kw):
        if "bigcorp" in prompt:
            return {"is_company": False}
        name = "Acme Language School" if "acme" in prompt else "Bright Homes"
        return {"is_company": True, "company_name": name, "country": "Uzbekistan" if "acme" in prompt else "UAE",
                "industry": "Education" if "acme" in prompt else "Real estate", "reason_fit": "Growing, needs ops help."}
    monkeypatch.setattr(llm, "ask_json", judge)

    summary = workflows.lead_finder(CFG, ctx, "", lambda: None)
    assert "Found 2 new leads" in summary
    ws = load_workbook(ctx.output_dir / "leads.xlsx").active
    rows = list(ws.iter_rows(values_only=True))
    assert list(rows[0]) == workflows.LEAD_COLUMNS
    by_name = {r[0]: r for r in rows[1:]}
    assert by_name["Acme Language School"][4] == "info@acme-school.uz"          # email taken from the page
    assert by_name["Bright Homes"][4] == "sales@bright-homes.ae"                 # found on the contact page
    assert "BigCorp" not in summary

    # A second run skips companies already in the sheet.
    summary2 = workflows.lead_finder(CFG, ctx, "", lambda: None)
    assert "Found 0 new leads" in summary2


def test_country_and_competitor_filters():
    targets = ["Türkiye", "Uzbekistan", "Kazakhstan", "UAE"]
    assert workflows._country_ok("Turkey", "https://x.com/", targets)
    assert workflows._country_ok("", "https://okul.com.tr/", targets)          # country from the .tr domain
    assert workflows._country_ok("Dubai, United Arab Emirates", "https://a.com/", targets)
    assert not workflows._country_ok("Armenia", "https://src.training-center.am/", targets)
    assert workflows._is_competitor({"company_name": "Risalat Consultants International"})
    assert not workflows._is_competitor({"company_name": "Istanbul Homes", "industry": "Real estate",
                                         "is_consulting_firm": True})   # model's flag alone is not trusted
    assert not workflows._is_competitor({"company_name": "Salam International School", "industry": "Education"})


def test_directory_filter():
    assert workflows._is_directory({"company_name": "KazakhstanYP", "industry": "Real Estate"})
    assert workflows._is_directory({"company_name": "DCCI", "industry": "Business Directory and B2B Portal"})
    assert workflows._is_directory({"company_name": "Edarabia", "reason_fit": "a leading education guide"})
    assert not workflows._is_directory({"company_name": "BSO", "industry": "Real Estate Management",
                                        "reason_fit": "Leading property manager in Dubai"})


def test_lead_finder_caps_leads_per_query(ctx, monkeypatch):
    PAGES.update({f"https://school{i}.uz/": f"Title: School {i}\nmail school{i}@school{i}.uz" for i in range(4)})
    monkeypatch.setattr(web_search, "search", lambda q, max_results=8: [
        {"title": f"School {i}", "url": f"https://school{i}.uz/", "snippet": ""} for i in range(4)])
    monkeypatch.setattr(llm, "ask_json", lambda p, system="", **kw: {
        "is_company": True, "company_name": "School", "country": "Uzbekistan", "industry": "Education", "reason_fit": "x"})
    cfg = {**CFG, "search_queries": ["only one query"], "max_leads_per_query": 2, "target_countries": ["Uzbekistan"]}
    assert "Found 2 new leads" in workflows.lead_finder(cfg, ctx, "", lambda: None)


def test_lead_finder_respects_stop(ctx, monkeypatch):
    monkeypatch.setattr(web_search, "search", lambda q, max_results=8: [])
    def stop():
        raise RuntimeError("stopped")
    with pytest.raises(RuntimeError):
        workflows.lead_finder(CFG, ctx, "", stop)


def test_proposal_writer_drafts_only(ctx, monkeypatch):
    tools.execute("spreadsheet_export", {"filename": "leads", "columns": workflows.LEAD_COLUMNS, "mode": "overwrite",
                                         "rows": [["Acme Language School", "https://acme-school.uz/", "Uzbekistan", "Education",
                                                   "info@acme-school.uz", "search", "Growing"],
                                                  ["Bright Homes", "https://bright-homes.ae/", "Türkiye", "Real estate",
                                                   "contact page: x", "search", "New office"]]}, ctx)
    pw = tools.ToolContext(conn=ctx.conn, agent_slug="proposal-writer", business_slug="nexora",
                           output_dir=ctx.businesses_dir / "nexora" / "outputs" / "proposal-writer",
                           businesses_dir=ctx.businesses_dir, provider="ollama", run_id=None)
    monkeypatch.setattr(llm, "ask_json", lambda p, system="", **kw: {"subject": "Hello", "body": "Dear team..."})
    monkeypatch.setattr(llm, "ask", lambda p, system="", **kw: llm.LLMReply("## Situation we observed\n...", "m", "stop"))
    summary = workflows.proposal_writer({"system_prompt": "About the business: Consulting.", "max_leads_per_run": 5}, pw, "", lambda: None)
    assert "Drafted 2" in summary and "(Russian)" in summary and "(Turkish)" in summary
    assert len(list((pw.output_dir / "documents").glob("proposal-*.md"))) == 2
    rows = ctx.conn.execute("SELECT status, payload FROM approvals").fetchall()
    assert len(rows) == 2 and all(r["status"] == "pending" for r in rows)            # waiting, never sent
    assert "Every lead already has a proposal" in workflows.proposal_writer(
        {"system_prompt": "", "max_leads_per_run": 5}, pw, "", lambda: None)


def test_inbox_assistant_replies_in_language_and_archives(ctx, monkeypatch):
    inbox = ctx.businesses_dir / "nexora" / "inbox"
    inbox.mkdir()
    (inbox / "tr.txt").write_text("From: ali@firma.com.tr\nMerhaba, danışmanlık ücretleriniz nedir?", encoding="utf-8")
    ia = tools.ToolContext(conn=ctx.conn, agent_slug="inbox-assistant", business_slug="nexora",
                           output_dir=ctx.businesses_dir / "nexora" / "outputs" / "inbox-assistant",
                           businesses_dir=ctx.businesses_dir, provider="ollama", run_id=None)
    monkeypatch.setattr(llm, "ask_json", lambda p, system="", **kw: {"language": "Turkish", "subject": "Re: Ücretler",
                                                                     "reply": "Merhaba Ali Bey, ..."})
    summary = workflows.inbox_assistant({"system_prompt": ""}, ia, "", lambda: None)
    assert "tr.txt: reply drafted in Turkish" in summary
    assert (inbox / "done" / "tr.txt").exists()
    import json
    payload = json.loads(ctx.conn.execute("SELECT payload FROM approvals").fetchone()[0])
    assert payload["to"] == "ali@firma.com.tr" and payload["language"] == "Turkish"


def test_market_researcher_cites_sources(ctx, monkeypatch):
    monkeypatch.setattr(web_search, "search", lambda q, max_results=5: [
        {"title": f"Article {q}", "url": f"https://news.example/{abs(hash(q))}", "snippet": "trend"}])
    monkeypatch.setattr(llm, "ask", lambda p, system="", **kw: llm.LLMReply("## Key trends\n- AI [1]", "m", "stop"))
    mr = tools.ToolContext(conn=ctx.conn, agent_slug="market-researcher", business_slug="nexora",
                           output_dir=ctx.businesses_dir / "nexora" / "outputs" / "market-researcher",
                           businesses_dir=ctx.businesses_dir, provider="ollama", run_id=None)
    summary = workflows.market_researcher({"system_prompt": "", "search_queries": ["a", "b"]}, mr, "", lambda: None)
    assert "weekly-report-" in summary
    report = next((mr.output_dir / "documents").glob("weekly-report-*.md")).read_text(encoding="utf-8")
    assert "## Sources" in report and "https://news.example/" in report


def test_detect_language():
    assert workflows.detect_language("Hello, we run a small e-learning company in London.") == "English"
    assert workflows.detect_language("Здравствуйте! У нас агентство недвижимости в Алматы.") == "Russian"
    assert workflows.detect_language("Merhaba, İstanbul'da özel bir okulumuz var. Görüşme yapabilir miyiz?") == "Turkish"
    assert workflows.detect_language("Assalomu alaykum! Samarqandda kompaniyamiz bor, biznes reja kerak.") == "Uzbek (Latin script)"
    assert workflows.detect_language("Ассалому алайкум! Бизга ёрдам керак, қурилиш компанияси.") == "Uzbek (Cyrillic script)"


def test_tidy_reply_removes_invented_contacts_and_repeats():
    src = "From: jasur@example.com\nNarxlar?"
    reply = "Assalomu alaykum!\nQo'ng'iroq qiling: 555-12345. Biz yordam beramiz. Biz yordam beramiz.\nHurmat bilan, Nexora"
    out = workflows.tidy_reply(reply, src)
    assert "555-12345" not in out and out.count("Biz yordam beramiz.") == 1
    assert out.startswith("Assalomu alaykum!\n") and out.endswith("Hurmat bilan, Nexora")   # line breaks kept
    assert workflows.invented_contacts("write to jasur@example.com", src) == []           # the client's own email is fine
    assert workflows.tidy_reply("Спасибо. <start_of_image>Цена зависит.", src) == "Спасибо. Цена зависит."


def test_clean_markdown():
    raw = "```markdown\n# Service Proposal for X\n\n## Situation we observed\nText\n```"
    assert workflows.clean_markdown(raw) == "## Situation we observed\nText"


def test_search_accepts_invented_argument_names():
    q = web_search.query_from_input({"q": "small businesses in ", "regions": "['UAE', 'Kazakhstan']", "num": "10"})
    assert q == "small businesses in UAE Kazakhstan"

