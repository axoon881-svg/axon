import json
from datetime import datetime, timedelta, timezone

import yaml
from fastapi.testclient import TestClient

from factory import db, main, network, xray

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)


def _ts(days_ago: float, hour_utc: int, minute: int = 0) -> int:
    d = (NOW - timedelta(days=days_ago)).replace(hour=hour_utc, minute=minute)
    return int(d.timestamp())


def _biz(base, conn, slug, name, extra):
    folder = base / slug
    folder.mkdir(parents=True)
    (folder / "business.yaml").write_text(yaml.safe_dump({"name": name, "slug": slug, "description": "", "goals": "",
                                                          "clarifications": [], **extra}, allow_unicode=True),
                                          encoding="utf-8")
    return db.create_business(conn, slug, name)


def _telegram_export(folder):
    """Two chats with the shop 'Plov House'. Tashkent = UTC+5."""
    chats = [
        {"name": "Ali", "type": "personal_chat", "messages": [
            # 23:10 local, price question, answered next morning (slow + after hours)
            {"type": "message", "date_unixtime": str(_ts(3, 18, 10)), "from": "Ali", "text": "Salom, osh narxi qancha?"},
            {"type": "message", "date_unixtime": str(_ts(2, 4, 30)), "from": "Plov House", "text": "35 000 so'm"},
            # 13:00 local, order, answered in 5 minutes
            {"type": "message", "date_unixtime": str(_ts(1, 8, 0)), "from": "Ali", "text": "2 ta buyurtma bermoqchiman"},
            {"type": "message", "date_unixtime": str(_ts(1, 8, 5)), "from": "Plov House", "text": "Qabul qilindi!"},
        ]},
        {"name": "Olga", "type": "personal_chat", "messages": [
            # 22:00 local, never answered, mentions a taxi and gives a phone number
            {"type": "message", "date_unixtime": str(_ts(2, 17, 0)), "from": "Olga",
             "text": [{"type": "plain", "text": "Сколько стоит доставка? И нужно такси в аэропорт, +998 90 123 45 67"}]},
        ]},
        {"name": "Spam group", "type": "public_channel", "messages": [
            {"type": "message", "date_unixtime": str(_ts(1, 9, 0)), "from": "x", "text": "narx qancha"}]},
    ]
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "result.json").write_text(json.dumps({"chats": {"list": chats}}, ensure_ascii=False), encoding="utf-8")


def test_xray_counts_lost_customers_and_money(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    base = tmp_path / "businesses"
    _biz(base, conn, "plov-house", "Plov House",
         {"xray": {"average_order": 100000, "currency": "so'm", "conversion": 0.5, "utc_offset": 5}})
    _telegram_export(base / "plov-house" / "xray")

    rep, path = xray.run(conn, "plov-house", base, now=NOW)
    assert rep.inquiries == 3 and rep.leads == 3                 # the public channel is ignored
    assert rep.unanswered_leads == 1 and rep.slow_leads == 1
    assert rep.after_hours_leads == 2 and rep.after_hours_unanswered == 1
    assert rep.lost_customers == 0.8                             # (1 + 0.5*1) * 0.5 -> 0.75 rounded
    assert rep.lost_money == 80000
    assert {f["key"] for f in rep.findings} == {"unanswered", "after_hours", "slow"}
    assert "80 000 so'm" in xray.headline(rep)
    assert path.is_file() and "How the estimate is calculated" in path.read_text(encoding="utf-8")
    assert xray.latest(conn, 1)["lost_money"] == 80000


def test_xray_reads_telegram_bot_and_handles_empty(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    base = tmp_path / "businesses"
    bid = _biz(base, conn, "shop", "Shop", {})
    rep, _ = xray.run(conn, "shop", base, now=NOW)
    assert rep.inquiries == 0 and "No customer messages" in xray.headline(rep)

    t0 = (NOW - timedelta(days=1)).isoformat()
    conn.execute("INSERT INTO tg_drafts (business_id, customer_chat_id, text, reply, status, created_at, decided_at) "
                 "VALUES (?, 7, 'How much is delivery?', 'It is free', 'sent', ?, ?)",
                 (bid, t0, (NOW - timedelta(days=1) + timedelta(minutes=2)).isoformat()))
    conn.commit()
    rep, _ = xray.run(conn, "shop", base, now=NOW)
    assert rep.inquiries == 1 and rep.findings == [] and rep.median_delay_min == 2.0
    assert "Good news" in xray.headline(rep)


def test_fix_button_adds_ai_operator(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    base = tmp_path / "businesses"
    _biz(base, conn, "plov-house", "Plov House", {})
    _telegram_export(base / "plov-house" / "xray")
    client = TestClient(main.create_app(db_path=tmp_path / "t.db", files_root=base, run_in_thread=False))

    assert "Run Money X-Ray" in client.get("/business/plov-house").text
    r = client.post("/business/plov-house/xray", follow_redirects=False)
    assert r.status_code == 303
    page = client.get("/business/plov-house/xray").text
    assert "never got an answer" in page and "Stop this" in page
    assert "Add your average order" in page                          # no price given yet: customers only

    r = client.post("/business/plov-house/xray/fix", follow_redirects=False)
    assert r.status_code == 303 and "ai-operator" in r.headers["location"]
    assert (base / "plov-house" / "agents" / "ai-operator" / "agent.yaml").is_file()
    assert "Stop this" not in client.get("/business/plov-house/xray").text    # already fixed
    assert "AI Operator" in client.get("/business/plov-house").text


def test_network_referral_flow(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    base = tmp_path / "businesses"
    _biz(base, conn, "plov-house", "Plov House", {"network": {"join": True, "offers": ["osh", "plov"]}})
    _biz(base, conn, "ravshan", "Ravshan Taxi",
         {"network": {"join": True, "offers": ["такси", "taxi", "taksi"], "commission_pct": 10, "contact": "@ravshan"}})
    _biz(base, conn, "quiet", "Quiet", {})                        # not on the network
    _telegram_export(base / "plov-house" / "xray")

    assert [m["slug"] for m in network.members(conn, base)] == ["plov-house", "ravshan"]
    made = network.scan(conn, "plov-house", base)
    assert len(made) == 1
    assert network.scan(conn, "plov-house", base) == []           # each message only once
    ref = network.referrals(conn)[0]
    assert ref["to_name"] == "Ravshan Taxi" and ref["need"] == "такси"
    assert "998" not in ref["excerpt"] and "[contact hidden]" in ref["excerpt"]   # customer's phone never shared
    appr = conn.execute("SELECT kind, payload, status FROM approvals").fetchone()
    assert appr["kind"] == "referral" and appr["status"] == "pending" and "@ravshan" in appr["payload"]

    client = TestClient(main.create_app(db_path=tmp_path / "t.db", files_root=base, run_in_thread=False))
    page = client.get("/network").text
    assert "Ravshan Taxi" in page and "suggested" in page
    client.post(f"/network/referrals/{made[0]}/close", data={"outcome": "sold", "amount": "200000"})
    ref = network.referrals(conn)[0]
    assert ref["status"] == "converted" and ref["commission"] == 20000
    bal = {b["name"]: b for b in network.balances(conn)}
    assert bal["Plov House"]["earned"] == 20000 and bal["Ravshan Taxi"]["owes"] == 20000
    assert "already closed" in client.post(f"/network/referrals/{made[0]}/close", data={"outcome": "lost"},
                                           follow_redirects=True).text

    r = client.post("/network/scan/quiet", follow_redirects=True)
    assert "not on the network" in r.text


def test_scrub_hides_contacts():
    s = network.scrub("call me +998 90 123-45-67 or a@b.uz, tg @olga_k, https://x.uz")
    assert "998" not in s and "a@b.uz" not in s and "@olga_k" not in s and "x.uz" not in s
