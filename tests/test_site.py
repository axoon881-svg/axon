import json

import pytest
from fastapi.testclient import TestClient

from factory import agent_library, billing, db, intake, llm, runner, site_app


@pytest.fixture
def site(tmp_path, monkeypatch):
    db_path = tmp_path / "t.db"
    files = tmp_path / "businesses"
    files.mkdir()
    # No real model calls in tests.
    monkeypatch.setattr(intake, "clarifying_questions", lambda n, d, g, **kw: ["Who are your customers?"])
    monkeypatch.setattr(llm, "ask_json", lambda *a, **k: {"agents": [
        {"key": "smm-planner", "why": "You asked for Instagram posts."},
        {"key": "ai-operator", "why": "You asked to answer customers."}]})
    started = []
    monkeypatch.setattr(runner, "run_agent", lambda path, conn=None, **kw: started.append(str(path)))
    app = site_app.create_site(db_path=db_path, files_root=files, run_in_thread=False, secret=b"k" * 32)
    return TestClient(app), db.connect(db_path), files, started


def signup(client, email="aziz@example.com", plan="trial"):
    return client.post("/signup", data={"name": "Aziz", "company": "Nukus Coffee", "email": email,
                                        "password": "longpassword", "plan": plan}, follow_redirects=False)


def build_team(client, name="Nukus Coffee", agents=("smm-planner", "ai-operator")):
    q = client.post("/app/new", data={"name": name, "description": "Coffee shop in Nukus",
                                      "request": "Instagram posts and answering customers"})
    assert "Who are your customers?" in q.text
    r = client.post("/app/new/design", data={"name": name, "description": "Coffee shop in Nukus",
                                             "request": "Instagram posts and answering customers",
                                             "question": ["Who are your customers?"], "answer": ["Students"]})
    assert "SMM Planner" in r.text and "You asked for Instagram posts." in r.text
    slug = intake.slugify(name)
    return client.post(f"/app/new/{slug}/approve", data={"agent": list(agents)}, follow_redirects=False), slug


def test_home_page_sells_the_product(site):
    client, *_ = site
    page = client.get("/").text
    for text in ("AI team vs hiring", "Write to businesses", "Pricing", "Most popular", "Does it send messages by itself?"):
        assert text in page
    assert "$1500" in page          # example human total from content.yaml (400+450+350+300)


def test_portal_requires_login(site):
    client, *_ = site
    r = client.get("/app", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"


def test_signup_trial_build_team_and_run(site):
    client, conn, files, started = site
    r = signup(client)
    assert r.status_code == 303 and r.headers["location"] == "/app/new"
    done, slug = build_team(client)
    assert done.status_code == 303 and done.headers["location"] == f"/app/b/{slug}"
    assert (files / slug / "agents" / "smm-planner" / "agent.yaml").exists()
    biz = conn.execute("SELECT client_id FROM businesses WHERE slug = ?", (slug,)).fetchone()
    assert biz["client_id"] == conn.execute("SELECT id FROM clients").fetchone()[0]
    page = client.get(f"/app/b/{slug}").text
    assert "SMM Planner" in page and "AI Operator" in page and "Run now" in page

    agent_id = conn.execute("SELECT id FROM agents WHERE slug = 'smm-planner'").fetchone()[0]
    client.post(f"/app/agents/{agent_id}/start")
    assert len(started) == 1


def test_trial_agent_limit_enforced(site):
    client, conn, files, _ = site
    signup(client)
    r, slug = build_team(client, agents=("smm-planner", "ai-operator", "lead-finder"))
    assert r.status_code == 200 and "allows 2 more agent" in r.text           # trial = 2 agents
    assert not (files / slug / "agents").exists()


def test_paid_plan_needs_payment_then_unlocks(site):
    client, conn, files, _ = site
    r = signup(client, plan="business")
    assert r.headers["location"] == "/app/billing"
    bill = client.get("/app/billing").text
    assert "Pay now (test mode)" in bill and "$19.00" in bill
    r, slug = build_team(client)
    assert "subscription isn&#39;t active" in r.text                           # pending payment blocks creation
    inv = conn.execute("SELECT id FROM invoices WHERE status = 'unpaid'").fetchone()[0]
    paid = client.post(f"/app/billing/pay/{inv}", follow_redirects=False)
    assert paid.headers["location"] == "/app/billing?paid=1"
    p = conn.execute("SELECT method, reference FROM payments").fetchone()
    assert (p["method"], p["reference"]) == ("test", "TEST MODE")
    r = client.post(f"/app/new/{slug}/approve", data={"agent": ["smm-planner", "ai-operator", "lead-finder"]},
                    follow_redirects=False)
    assert r.status_code == 303                                                # business plan allows 6


def test_clients_cannot_see_each_other(site):
    client, conn, files, _ = site
    signup(client, "a@example.com")
    _, slug = build_team(client)
    other = TestClient(client.app)
    signup(other, "b@example.com")
    assert other.get(f"/app/b/{slug}").status_code == 404
    agent_id = conn.execute("SELECT id FROM agents LIMIT 1").fetchone()[0]
    assert other.post(f"/app/agents/{agent_id}/start").status_code == 404
    # The same business name can't be taken over by another client.
    r = other.post("/app/new", data={"name": "Nukus Coffee", "description": "x", "request": "posts"})
    assert "already taken" in r.text
    # Can't pay someone else's invoice.
    billing.choose_plan(conn, 1, "starter")
    inv = conn.execute("SELECT id FROM invoices WHERE client_id = 1").fetchone()[0]
    assert other.post(f"/app/billing/pay/{inv}").status_code == 404


def test_client_approves_own_drafts(site):
    client, conn, files, _ = site
    signup(client)
    _, slug = build_team(client)
    agent_id = conn.execute("SELECT id FROM agents WHERE slug = 'ai-operator'").fetchone()[0]
    run_id = conn.execute("INSERT INTO runs (agent_id, started_at, status) VALUES (?, ?, 'done')", (agent_id, db.now())).lastrowid
    conn.commit()
    appr = db.request_approval(conn, "email", {"to": "guest@example.com", "subject": "Re: hours", "body": "We open at 8.",
                                               "language": "English", "context": "", "agent": "ai-operator"}, run_id=run_id)
    page = client.get(f"/app/b/{slug}").text
    assert "We open at 8." in page and "Copy text" in page
    client.post(f"/app/drafts/{appr}/approve")
    assert conn.execute("SELECT status FROM approvals WHERE id = ?", (appr,)).fetchone()[0] == "approved"


def test_login_logout(site):
    client, *_ = site
    signup(client)
    client.post("/logout")
    assert client.get("/app", follow_redirects=False).status_code == 303
    bad = client.post("/login", data={"email": "aziz@example.com", "password": "wrong"})
    assert "Wrong email or password" in bad.text
    ok = client.post("/login", data={"email": "aziz@example.com", "password": "longpassword"}, follow_redirects=False)
    assert ok.status_code == 303 and client.get("/app").status_code == 200


def test_cross_site_post_refused(site):
    client, *_ = site
    r = client.post("/signup", data={"name": "x"}, headers={"origin": "https://evil.example"})
    assert r.status_code == 403


def test_model_order_and_plan_limit_on_ticks(monkeypatch):
    monkeypatch.setattr(llm, "ask_json", lambda *a, **k: {"agents": [
        {"key": "ai-operator", "why": "Answers your customers on Instagram."},
        {"key": "smm-planner", "why": "Plans your weekly Instagram posts."},
        {"key": "lead-finder", "why": "Finds offices nearby that order coffee."}]})
    agents = agent_library.propose({"name": "Cafe"}, "anything")
    assert [a["slug"] for a in agents[:3]] == ["ai-operator", "smm-planner", "lead-finder"]
    agent_library.limit_recommended(agents, 2)
    assert [a["slug"] for a in agents if a["recommended"]] == ["ai-operator", "smm-planner"]
    assert agents[2]["why"] == "Finds offices nearby that order coffee."   # still explained, just not pre-ticked


def test_library_keyword_fallback(monkeypatch):
    def boom(*a, **k):
        raise llm.LLMError("model down")
    monkeypatch.setattr(llm, "ask_json", boom)
    agents = agent_library.propose({"name": "Cafe", "description": "coffee"}, "Plan Instagram posts and find clients")
    rec = [a["slug"] for a in agents if a["recommended"]]
    assert "smm-planner" in rec and "lead-finder" in rec
    assert all(a.get("workflow") for a in agents)              # every library agent works on a local model

