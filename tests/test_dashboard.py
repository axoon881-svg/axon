import json

import pytest
from fastapi.testclient import TestClient

from factory import db, main, runner


@pytest.fixture
def setup(tmp_path, monkeypatch):
    db_path = tmp_path / "t.db"
    conn = db.connect(db_path)
    biz = db.create_business(conn, "nexora", "Nexora", "Global consulting", "Find SMB clients")
    agent = db.create_agent(conn, biz, "lead-finder", "Lead Finder", "Finds leads", str(tmp_path / "agent.yaml"))
    run_id = conn.execute("INSERT INTO runs (agent_id, started_at, finished_at, status, summary) VALUES (?, ?, ?, 'done', ?)",
                          (agent, db.now(), db.now(), "Found 10 leads.")).lastrowid
    files = tmp_path / "files"
    files.mkdir()
    (files / "leads.xlsx").write_bytes(b"xlsx-bytes")
    conn.execute("INSERT INTO outputs (run_id, kind, path, created_at) VALUES (?, 'spreadsheet', ?, ?)",
                 (run_id, str(files / "leads.xlsx"), db.now()))
    conn.execute("INSERT INTO outputs (run_id, kind, path, created_at) VALUES (?, 'file', ?, ?)",
                 (run_id, str(tmp_path / "secret.txt"), db.now()))
    (tmp_path / "secret.txt").write_text("outside the allowed folder")
    conn.commit()
    appr = db.request_approval(conn, "email", {"to": "info@acme.uz", "subject": "Hello Acme", "body": "Salom!",
                                               "language": "Uzbek", "context": "Lead 1", "agent": "lead-finder"}, run_id=run_id)

    started = []
    monkeypatch.setattr(runner, "run_agent", lambda path, conn=None, **kw: started.append(str(path)))
    app = main.create_app(db_path=db_path, files_root=files, run_in_thread=False)
    return TestClient(app), conn, agent, run_id, appr, started


def test_pages_render(setup):
    client, *_ = setup
    home = client.get("/")
    assert home.status_code == 200 and "Nexora" in home.text and "Found 10 leads." in home.text
    assert '<span class="badge">1</span>' in home.text            # pending approvals badge
    biz = client.get("/business/nexora")
    assert biz.status_code == 200 and "Lead Finder" in biz.text and "Start" in biz.text
    assert client.get("/business/nope").status_code == 404
    assert client.get("/log").status_code == 200


def test_run_page_and_safe_downloads(setup):
    client, conn, agent, run_id, *_ = setup
    page = client.get(f"/runs/{run_id}")
    assert page.status_code == 200 and "leads.xlsx" in page.text and "Hello Acme" in page.text
    ok = client.get("/outputs/1")
    assert ok.status_code == 200 and ok.content == b"xlsx-bytes"
    assert client.get("/outputs/2").status_code == 404               # file outside businesses/ is refused
    assert client.get("/outputs/99").status_code == 404


def test_approve_and_reject(setup):
    client, conn, _, _, appr, _ = setup
    page = client.get("/approvals")
    assert "Salom!" in page.text and "Approve" in page.text
    r = client.post(f"/approvals/{appr}/approve", follow_redirects=False)
    assert r.status_code == 303
    assert conn.execute("SELECT status FROM approvals WHERE id = ?", (appr,)).fetchone()[0] == "approved"
    assert "Nothing is waiting" in client.get("/approvals").text
    assert client.post(f"/approvals/{appr}/delete").status_code == 404
    actions = [r[0] for r in conn.execute("SELECT action FROM action_log")]
    assert "approval_approved" in actions


def test_start_and_stop(setup):
    client, conn, agent, _, _, started = setup
    r = client.post(f"/agents/{agent}/start", follow_redirects=False)
    assert r.status_code == 303 and started == [str(conn.execute("SELECT config_path FROM agents").fetchone()[0])]

    conn.execute("UPDATE agents SET status = 'running'")
    conn.commit()
    assert client.post(f"/agents/{agent}/start").status_code == 409  # can't start twice
    client.post(f"/agents/{agent}/stop")
    assert conn.execute("SELECT status FROM agents").fetchone()[0] == "stopping"


def test_double_click_starts_only_one_run(setup, monkeypatch):
    client, conn, agent, *_ = setup
    launches = []
    monkeypatch.setattr(main, "_launch", lambda app, path: launches.append(path))  # run stays "in flight"
    assert client.post(f"/agents/{agent}/start", follow_redirects=False).status_code == 303
    assert client.post(f"/agents/{agent}/start", follow_redirects=False).status_code == 409
    assert len(launches) == 1
    assert conn.execute("SELECT status FROM agents").fetchone()[0] == "starting"
    assert "starting…" in client.get("/business/nexora").text


def test_failed_launch_releases_the_agent(setup, monkeypatch):
    client, conn, agent, *_ = setup
    def boom(path, conn=None, **kw):
        raise ValueError("bad config")
    monkeypatch.setattr(runner, "run_agent", boom)
    client.post(f"/agents/{agent}/start")
    assert conn.execute("SELECT status FROM agents").fetchone()[0] == "stopped"


def test_cross_site_posts_are_refused(setup):
    client, conn, agent, _, appr, started = setup
    r = client.post(f"/approvals/{appr}/approve", headers={"origin": "https://evil.example"})
    assert r.status_code == 403
    assert client.post(f"/agents/{agent}/start", headers={"origin": "https://evil.example"}).status_code == 403
    assert conn.execute("SELECT status FROM approvals").fetchone()[0] == "pending" and started == []


def test_new_business_flow(tmp_path, monkeypatch):
    from factory import designer, intake
    db_path = tmp_path / "t.db"
    files = tmp_path / "businesses"
    files.mkdir()
    monkeypatch.setattr(intake, "clarifying_questions", lambda n, d, g: ["Who are your customers?", "Opening hours?"])
    monkeypatch.setattr(designer, "propose_agents", lambda profile: [
        designer._clean_agent({"name": "Social Media Helper", "role": "Instagram posts", "tools": ["save_document"],
                               "instructions": "Write posts.", "schedule": "weekly"}),
        designer._clean_agent({"name": "Review Responder", "role": "Replies to reviews", "tools": ["email_draft"],
                               "instructions": "Draft replies.", "schedule": "daily"}),
    ])
    client = TestClient(main.create_app(db_path=db_path, files_root=files, run_in_thread=False))

    assert "Describe the business" in client.get("/new").text
    q = client.post("/new", data={"name": "Nukus Coffee", "description": "Coffee shop in Nukus", "goals": "More customers"})
    assert q.status_code == 200 and "Who are your customers?" in q.text
    r = client.post("/new/design", data={"name": "Nukus Coffee", "description": "Coffee shop in Nukus", "goals": "",
                                         "question": ["Who are your customers?", "Opening hours?"],
                                         "answer": ["Students", ""]})
    assert r.status_code == 200 and "Social Media Helper" in r.text and "Review Responder" in r.text
    business_yaml = (files / "nukus-coffee" / "business.yaml").read_text(encoding="utf-8")
    assert "Students" in business_yaml and "(no answer)" in business_yaml

    none = client.post("/new/nukus-coffee/approve", data={})
    assert "Tick at least one agent" in none.text
    done = client.post("/new/nukus-coffee/approve", data={"agent": ["social-media-helper"]}, follow_redirects=False)
    assert done.status_code == 303 and done.headers["location"] == "/business/nukus-coffee"
    assert (files / "nukus-coffee" / "agents" / "social-media-helper" / "agent.yaml").exists()
    assert not (files / "nukus-coffee" / "agents" / "review-responder").exists()   # not approved -> not created
    page = client.get("/business/nukus-coffee").text
    assert "Social Media Helper" in page and "weekly" in page


def test_new_business_requires_name(tmp_path):
    client = TestClient(main.create_app(db_path=tmp_path / "t.db", files_root=tmp_path, run_in_thread=False))
    r = client.post("/new", data={"name": "", "description": ""})
    assert "Please fill in" in r.text


def test_restart_clears_only_silent_runs(tmp_path):
    db_path = tmp_path / "t.db"
    conn = db.connect(db_path)
    biz = db.create_business(conn, "x", "X")
    old_agent = db.create_agent(conn, biz, "old", "Old")
    live_agent = db.create_agent(conn, biz, "live", "Live")
    conn.execute("UPDATE agents SET status = 'running'")
    old = conn.execute("INSERT INTO runs (agent_id, started_at) VALUES (?, '2026-01-01T00:00:00+00:00')", (old_agent,)).lastrowid
    live = conn.execute("INSERT INTO runs (agent_id, started_at) VALUES (?, '2026-01-01T00:00:00+00:00')", (live_agent,)).lastrowid
    conn.commit()
    db.log_action(conn, "live", "model_step", {"run_id": live})       # recent activity: still working
    main.create_app(db_path=db_path)
    status = dict(conn.execute("SELECT id, status FROM runs").fetchall())
    assert status[old] == "failed" and status[live] == "running"
    agents = dict(conn.execute("SELECT slug, status FROM agents").fetchall())
    assert agents == {"old": "stopped", "live": "running"}
