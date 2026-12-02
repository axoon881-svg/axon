from fastapi.testclient import TestClient

from factory import agent_library, billing, db, site_app


def make(tmp_path):
    client = TestClient(site_app.create_site(db_path=tmp_path / "t.db", files_root=tmp_path, run_in_thread=False,
                                             secret=b"k" * 32))
    return client, db.connect(tmp_path / "t.db")


def signup(client, plan="trial", email="a@example.com"):
    client.post("/signup?lang=ru", data={"name": "A", "email": email, "password": "longpassword", "plan": plan})


def test_every_pack_uses_real_agents_and_four_languages():
    keys = {a["key"] for a in agent_library.load_library()}
    for lang in ("en", "ru", "kk", "uz"):
        for p in agent_library.load_packs(lang):
            assert p["name"] and p["blurb"] and set(p["agents"]) <= keys, (lang, p["key"])
            assert "{city}" in p["description"]


def test_pack_launches_team_without_prompts(tmp_path):
    client, conn = make(tmp_path)
    signup(client)                                  # trial: room for 2 agents
    assert "Кафе или ресторан" in client.get("/app/new").text
    r = client.post("/app/new/pack", data={"pack": "cafe", "name": "Plov House", "city": "Nukus"})
    assert r.status_code == 200 and "Команда готова" in r.text and "2 из 5" in r.text
    slugs = [x[0] for x in conn.execute("SELECT slug FROM agents ORDER BY id")]
    assert slugs == ["smm-planner", "ai-operator"]   # the pack's first two, in priority order
    cfg = (tmp_path / "plov-house" / "agents" / "smm-planner" / "agent.yaml").read_text(encoding="utf-8")
    assert "Nukus" in cfg and "Russian" in cfg


def test_pack_on_business_plan_gets_all_five(tmp_path):
    client, conn = make(tmp_path)
    signup(client, email="b@example.com")
    cid = conn.execute("SELECT id FROM clients").fetchone()[0]
    billing.choose_plan(conn, cid, "business")
    inv = conn.execute("SELECT id FROM invoices WHERE client_id = ?", (cid,)).fetchone()[0]
    billing.record_payment(conn, inv, "test", "t", recorded_by="test")
    client.post("/app/new/pack", data={"pack": "realtor", "name": "Nukus Realty", "city": ""})
    assert conn.execute("SELECT COUNT(*) FROM agents").fetchone()[0] == 5


def test_setup_request_is_saved(tmp_path):
    client, conn = make(tmp_path)
    r = client.post("/setup-request", data={"name": "Aziz", "contact": "+998 90 123 45 67", "business": "Cafe"},
                    follow_redirects=False)
    assert r.status_code == 303 and "setup=ok" in r.headers["location"]
    row = conn.execute("SELECT name, contact, status FROM setup_requests").fetchone()
    assert tuple(row) == ("Aziz", "+998 90 123 45 67", "new")
    bad = client.post("/setup-request", data={"name": "X", "contact": "12"}, follow_redirects=False)
    assert "setup=invalid" in bad.headers["location"]
    assert conn.execute("SELECT COUNT(*) FROM setup_requests").fetchone()[0] == 1


def test_owner_sees_and_updates_setup_requests(tmp_path):
    from factory import main
    conn = db.connect(tmp_path / "t.db")
    conn.execute("INSERT INTO setup_requests (name, contact, created_at) VALUES ('Aziz', '@aziz', '2026-12-01T10:00')")
    conn.commit()
    owner = TestClient(main.create_app(db_path=tmp_path / "t.db", files_root=tmp_path, run_in_thread=False))
    assert "Aziz" in owner.get("/setup-requests").text
    owner.post("/setup-requests/1/status", data={"status": "contacted"})
    assert conn.execute("SELECT status FROM setup_requests").fetchone()[0] == "contacted"


def test_home_shows_templates_setup_and_new_prices(tmp_path):
    client, _ = make(tmp_path)
    page = client.get("/?lang=ru").text
    assert "Запуск за 5 минут" in page and "Нет времени?" in page and "490 000 сум" in page
    assert "129 000 сум" in page
