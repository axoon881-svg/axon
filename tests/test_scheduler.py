from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from factory import billing, db, scheduler, site_app

L = scheduler.LOCAL


def at(day, hour, minute=0):
    """A moment in local (UTC+5) time, returned in UTC like the real clock."""
    return datetime(2026, 12, day, hour, minute, tzinfo=L).astimezone(timezone.utc)


@pytest.fixture
def world(tmp_path):
    """A client on an active trial with one business: a daily agent, a weekly agent and a manual one."""
    from factory import accounts
    conn = db.connect(tmp_path / "t.db")
    cid = accounts.create_client(conn, "A", "a@example.com", "", "longpassword")
    billing.start_trial(conn, cid)
    bid = db.create_business(conn, "plov-house", "Plov House", "A café.")
    conn.execute("UPDATE businesses SET client_id = ? WHERE id = ?", (cid, bid))
    ids = {}
    for slug, sched in (("smm", "daily"), ("research", "weekly"), ("writer", "manual")):
        cfg = tmp_path / f"{slug}.yaml"
        cfg.write_text(f"schedule: {sched}\n", encoding="utf-8")
        ids[slug] = db.create_agent(conn, bid, slug, slug.title(), "", str(cfg))
    conn.execute("UPDATE agents SET created_at = ?", (at(1, 8).isoformat(),))   # created Tue 1 Dec, 08:00 local
    conn.commit()
    return conn, bid, ids


def due(conn, when):
    return sorted(a["slug"] for a in scheduler.due_agents(conn, when))


def test_daily_runs_at_nine_and_only_once(world):
    conn, bid, ids = world
    assert due(conn, at(2, 8, 59)) == ["smm"]             # yesterday's 9:00 slot was after creation: still owed
    ran = scheduler.run_due(conn, lambda cfg: conn.execute(
        "INSERT INTO runs (agent_id, started_at, status) VALUES (?, ?, 'done')", (ids["smm"], at(2, 9, 1).isoformat())))
    assert ran == ["smm"]
    assert due(conn, at(2, 15)) == []                      # ran in today's slot: nothing more today
    assert due(conn, at(3, 9, 0)) == ["smm"]               # next morning it is due again


def test_weekly_waits_for_monday_and_manual_never_runs(world):
    conn, _, _ = world
    assert "research" not in due(conn, at(5, 10))          # Saturday: last Monday's slot was before creation
    assert "research" in due(conn, at(7, 9, 5))            # Monday 7 Dec, 9:05
    assert "writer" not in due(conn, at(7, 9, 5))


def test_switch_off_and_inactive_plan_stop_autorun(world):
    conn, bid, _ = world
    scheduler.save_settings(conn, bid, autorun=False, report=True)
    assert due(conn, at(3, 10)) == []
    scheduler.save_settings(conn, bid, autorun=True, report=True)
    conn.execute("UPDATE subscriptions SET status = 'expired'")
    conn.commit()
    assert due(conn, at(3, 10)) == []


def test_next_run_times():
    assert scheduler.next_run("daily", datetime(2026, 12, 2, 10, tzinfo=L)) == datetime(2026, 12, 3, 9, tzinfo=L)
    assert scheduler.next_run("daily", datetime(2026, 12, 2, 8, tzinfo=L)) == datetime(2026, 12, 2, 9, tzinfo=L)
    assert scheduler.next_run("weekly", datetime(2026, 12, 2, 10, tzinfo=L)) == datetime(2026, 12, 7, 9, tzinfo=L)
    assert scheduler.next_run("manual", datetime(2026, 12, 2, 10, tzinfo=L)) is None


def test_evening_report_sent_once_in_bot_language(world):
    conn, bid, ids = world
    conn.execute("INSERT INTO runs (agent_id, started_at, status) VALUES (?, ?, 'done')", (ids["smm"], at(2, 9, 1).isoformat()))
    conn.execute("""INSERT INTO tg_drafts (business_id, customer_chat_id, text, reply, status, created_at, decided_at)
                    VALUES (?, 5, 'q', 'a', 'sent', ?, ?)""", (bid, at(2, 12).isoformat(), at(2, 12).isoformat()))
    conn.execute("""INSERT INTO telegram_bots (business_id, token, username, link_code, owner_chat_id, lang, created_at)
                    VALUES (?, 't', 'bot', 'c', 777, 'ru', ?)""", (bid, db.now()))
    conn.commit()
    sent = []
    sender = lambda bot, text: sent.append((bot["owner_chat_id"], text))
    assert scheduler.send_reports(conn, at(2, 19, 59), sender) == []        # not before 20:00
    assert scheduler.send_reports(conn, at(2, 20, 1), sender) == [bid]
    chat, text = sent[0]
    assert chat == 777 and "Вечерний отчёт · Plov House · 02.12" in text
    assert "1 готово" in text and "отправлено ответов 1" in text and "Завтра в 9:00: Smm" in text
    assert scheduler.send_reports(conn, at(2, 22), sender) == []            # once a day
    assert scheduler.send_reports(conn, at(3, 20, 5), sender) == [bid]      # next evening again
    assert "Тихий день" in sent[-1][1]


def test_report_switch_off(world):
    conn, bid, _ = world
    conn.execute("""INSERT INTO telegram_bots (business_id, token, username, link_code, owner_chat_id, lang, created_at)
                    VALUES (?, 't', 'bot', 'c', 777, 'en', ?)""", (bid, db.now()))
    scheduler.save_settings(conn, bid, autorun=True, report=False)
    assert scheduler.send_reports(conn, at(2, 21), lambda b, t: None) == []


def test_portal_shows_and_saves_automation(tmp_path):
    client = TestClient(site_app.create_site(db_path=tmp_path / "t.db", files_root=tmp_path, run_in_thread=False,
                                             secret=b"k" * 32))
    client.post("/signup?lang=ru", data={"name": "A", "email": "a@example.com", "password": "longpassword", "plan": "trial"})
    client.post("/app/new/pack", data={"pack": "cafe", "name": "Plov House", "city": "Nukus"})
    page = client.get("/app/b/plov-house").text
    # café pack on a trial: SMM planner (weekly) + AI operator (manual: answers when messages arrive)
    assert "Автоматизация" in page and "Агенты работают сами" in page and "По понедельникам в 9:00" in page
    assert "следующий:" in page
    r = client.post("/app/b/plov-house/automation", data={"report": "1"})       # autorun unticked
    assert "Сохранено." in r.text and "на паузе" in r.text
    conn = db.connect(tmp_path / "t.db")
    assert scheduler.settings(conn, conn.execute("SELECT id FROM businesses").fetchone()[0])["autorun"] is False
