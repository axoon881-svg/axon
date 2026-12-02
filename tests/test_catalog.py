import pytest
from fastapi.testclient import TestClient

from factory import agent_library, intake, site_app, workflows


def test_catalog_has_150_plus_unique_agents_in_four_languages():
    lib = agent_library.load_library()
    assert len(lib) >= 150
    assert len({a["key"] for a in lib}) == len(lib)
    assert len({intake.slugify(a["name"]) for a in lib}) == len(lib)      # agent folders never collide
    cats = dict(agent_library.categories())
    for a in lib:
        assert a["category"] in cats, a["key"]
        if "i18n" in a:
            assert set(a["i18n"]) == {"en", "ru", "kk", "uz"} and all(n and r for n, r in a["i18n"].values()), a["key"]
            assert a["workflow"] in workflows.WORKFLOWS and a["brief"]


def test_shortlist_keeps_core_and_finds_matches():
    lib = agent_library.load_library()
    picks = [a["key"] for a in agent_library.shortlist("кафе меню доставка", lib)]
    assert picks[:5] == ["lead-finder", "outreach-writer", "ai-operator", "smm-planner", "market-researcher"]
    assert "menu-writer" in picks and len(picks) <= 25


def test_agent_text_by_key_and_by_folder_slug():
    assert agent_library.agent_text("menu-writer", "uz")["name"] == "Menyu tavsiflari"
    assert agent_library.agent_text(intake.slugify("Menu Writer"), "ru")["name"] == "Описания меню"
    assert agent_library.agent_text("lead-finder", "ru") == {}          # core agents are translated in site/i18n


def test_writer_engine_saves_a_document(monkeypatch):
    saved = {}
    monkeypatch.setattr(workflows, "_ask_text", lambda cfg, ctx, prompt, system: "## Menu\n- Plov: rice, carrots, lamb.")
    monkeypatch.setattr(workflows.tools, "execute", lambda name, args, ctx: (saved.update(name=name, **args), None)[1])
    cfg = {"name": "Menu Writer", "library_key": "menu-writer", "brief": "Write menu descriptions.",
           "system_prompt": "About the business: a café in Nukus"}
    summary = workflows.writer(cfg, None, "Do one run of your job now.", lambda: None)
    assert saved["name"] == "save_document" and saved["filename"].startswith("menu-writer-")
    assert "Plov" in saved["content"] and "menu-writer" in summary


@pytest.mark.parametrize("lang,title", [("en", "157 ready AI agents"), ("ru", "157 готовых ИИ-агентов"),
                                        ("kk", "157 дайын ЖИ-агент"), ("uz", "157 ta tayyor SI agenti")])
def test_catalog_page(tmp_path, lang, title):
    client = TestClient(site_app.create_site(db_path=tmp_path / "t.db", files_root=tmp_path, run_in_thread=False,
                                             secret=b"k" * 32))
    page = client.get(f"/agents?lang={lang}").text
    assert title in page
    assert page.count('class="card agent-tile"') == len(agent_library.load_library())


def test_review_page_offers_whole_catalog(tmp_path, monkeypatch):
    from factory import llm
    monkeypatch.setattr(intake, "clarifying_questions", lambda *a, **k: ["Who are your customers?"])
    monkeypatch.setattr(llm, "ask_json", lambda *a, **k: {"agents": [{"key": "menu-writer", "why": "You asked for menu texts."}]})
    client = TestClient(site_app.create_site(db_path=tmp_path / "t.db", files_root=tmp_path, run_in_thread=False,
                                             secret=b"k" * 32))
    client.post("/signup?lang=ru", data={"name": "A", "email": "a@example.com", "password": "longpassword", "plan": "trial"})
    form = {"name": "Plov House", "description": "Кафе", "request": "меню"}
    page = client.post("/app/new/design", data={**form, "question": ["Q"], "answer": ["A"]}).text
    assert page.count('name="agent"') == len(agent_library.load_library())   # every agent can be ticked
    assert page.count('class="cat-group"') >= 15 and "Все 157 агентов" in page
    assert 'value="menu-writer" checked' in page and "Описания меню" in page
    client.post("/app/new/plov-house/approve", data={"agent": ["menu-writer", "tender-finder"]})
    cfg = (tmp_path / "plov-house" / "agents" / "menu-writer" / "agent.yaml").read_text(encoding="utf-8")
    assert "workflow: writer" in cfg and "doc_language: Russian" in cfg and "gemma3:4b" in cfg


def test_local_model_name_never_reaches_claude(monkeypatch):
    from factory import llm
    seen = {}
    monkeypatch.setattr(llm, "ask_claude", lambda prompt, system="", model=None, **kw: seen.update(model=model) or
                        llm.LLMReply(text="{}", model="claude-opus-5-5", stop_reason="end_turn", input_tokens=1, output_tokens=1))
    llm.ask("hi", provider="anthropic", model="gemma3:4b", num_predict=400)
    assert seen["model"] is None                                   # falls back to DEFAULT_MODEL
    llm.ask("hi", provider="anthropic", model="claude-sonnet-5-5")
    assert seen["model"] == "claude-sonnet-5-5"


def test_local_prices_on_pricing(tmp_path):
    client = TestClient(site_app.create_site(db_path=tmp_path / "t.db", files_root=tmp_path, run_in_thread=False,
                                             secret=b"k" * 32))
    uz = client.get("/?lang=uz").text
    assert "129 000 so‘m" in uz and 'data-kzt="4 990 ₸"' in uz
    assert ">4 990 ₸<" in client.get("/?lang=kk").text                # Kazakh visitors see tenge first
