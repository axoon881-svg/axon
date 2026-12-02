"""A client must never change another client's business, nor the owner's own businesses, by name."""
from fastapi.testclient import TestClient

from factory import db, intake, site_app


def two_clients(tmp_path, monkeypatch):
    from factory import llm
    monkeypatch.setattr(intake, "clarifying_questions", lambda *a, **k: ["Q?"])
    monkeypatch.setattr(llm, "ask_json", lambda *a, **k: {"agents": [{"key": "ai-operator", "why": "Answers customers."}]})
    app = site_app.create_site(db_path=tmp_path / "t.db", files_root=tmp_path, run_in_thread=False, secret=b"k" * 32)
    alice, mallory = TestClient(app), TestClient(app)
    for client, email in ((alice, "alice@example.com"), (mallory, "mallory@example.com")):
        client.post("/signup?lang=en", data={"name": email[:5], "email": email, "password": "longpassword", "plan": "trial"})
    return alice, mallory, db.connect(tmp_path / "t.db")


def design(client, name, description):
    return client.post("/app/new/design", data={"name": name, "description": description, "request": "replies",
                                                "question": ["Q?"], "answer": ["a"]})


def test_direct_design_call_cannot_overwrite_another_clients_business(tmp_path, monkeypatch):
    alice, mallory, conn = two_clients(tmp_path, monkeypatch)
    design(alice, "Plov House", "Alice's real café")
    r = design(mallory, "Plov House", "HACKED")
    assert "already taken" in r.text
    assert conn.execute("SELECT description FROM businesses WHERE slug = 'plov-house'").fetchone()[0] == "Alice's real café"
    assert "Alice's real café" in (tmp_path / "plov-house" / "business.yaml").read_text(encoding="utf-8")
    assert "HACKED" not in (tmp_path / "plov-house" / "proposal.yaml").read_text(encoding="utf-8")


def test_owner_dashboard_business_without_client_is_protected(tmp_path, monkeypatch):
    alice, mallory, conn = two_clients(tmp_path, monkeypatch)
    db.create_business(conn, "nexora", "Nexora", "Owner's own consulting business")
    for path in ("/app/new/design", "/app/new"):
        r = mallory.post(path, data={"name": "Nexora", "description": "HACKED", "request": "x", "question": ["Q?"], "answer": ["a"]})
        assert "already taken" in r.text, path
    r = mallory.post("/app/new/pack", data={"pack": "cafe", "name": "Nexora", "city": "X"})
    assert "already taken" in r.text
    row = conn.execute("SELECT description, client_id FROM businesses WHERE slug = 'nexora'").fetchone()
    assert tuple(row) == ("Owner's own consulting business", None)


def test_design_endpoint_enforces_business_limit(tmp_path, monkeypatch):
    alice, _, conn = two_clients(tmp_path, monkeypatch)
    design(alice, "First Cafe", "one")                       # trial plan: 1 business
    r = design(alice, "Second Cafe", "two")
    assert "no room for another business" in r.text
    assert conn.execute("SELECT COUNT(*) FROM businesses WHERE slug = 'second-cafe'").fetchone()[0] == 0
    ok = design(alice, "First Cafe", "updated by its owner")  # updating your own business is fine
    assert "already taken" not in ok.text and "no room" not in ok.text
