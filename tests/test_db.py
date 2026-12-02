import json

from factory import db


def test_schema_and_basic_flow(tmp_path):
    conn = db.connect(tmp_path / "test.db")
    tables = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"businesses", "agents", "runs", "outputs", "approvals", "action_log"} <= tables

    biz = db.create_business(conn, "nexora", "Nexora", "Global consulting", "Find SMB clients")
    agent = db.create_agent(conn, biz, "lead-finder", "Lead Finder", "Finds potential clients")
    assert agent > 0

    # Outbound actions wait for a human and are logged.
    appr = db.request_approval(conn, "email", {"to": "client@example.com", "body": "Hello"})
    row = conn.execute("SELECT status FROM approvals WHERE id = ?", (appr,)).fetchone()
    assert row["status"] == "pending"

    db.decide_approval(conn, appr, approved=False)
    row = conn.execute("SELECT status FROM approvals WHERE id = ?", (appr,)).fetchone()
    assert row["status"] == "rejected"

    actions = [r["action"] for r in conn.execute("SELECT action FROM action_log ORDER BY id")]
    assert actions == ["business_created", "agent_created", "approval_requested", "approval_rejected"]
    detail = json.loads(conn.execute("SELECT detail FROM action_log WHERE id = 1").fetchone()["detail"])
    assert detail == {"slug": "nexora"}
