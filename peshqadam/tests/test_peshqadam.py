"""The board ranks by total paid; only a real, authenticated Payme/Click callback with the exact amount moves anyone."""
import base64
import hashlib

import pytest
from fastapi.testclient import TestClient

from peshqadam import board, db
from peshqadam.app import create_app

KEY = "payme-key"
SECRET = "click-secret"


@pytest.fixture
def web(tmp_path, monkeypatch):
    monkeypatch.setenv("PAYME_MERCHANT_ID", "m1")
    monkeypatch.setenv("PAYME_KEY", KEY)
    monkeypatch.setenv("CLICK_SERVICE_ID", "77")
    monkeypatch.setenv("CLICK_MERCHANT_ID", "88")
    monkeypatch.setenv("CLICK_SECRET_KEY", SECRET)
    monkeypatch.setenv("ADMIN_PASSWORD", "adminpass")
    monkeypatch.delenv("DEV_PAYMENTS", raising=False)
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    app = create_app(tmp_path / "t.db")
    client = TestClient(app)
    client.conn = app.state.conn
    return client


def new_order(web, title="Chorsu Non", amount=10000, url="instagram.com/chorsunon"):
    r = web.post("/api/orders", json={"title": title, "url": url, "category": "dokon", "amount": str(amount)})
    assert r.status_code == 200, r.text
    return r.json()


def oid(web, token):
    return web.conn.execute("SELECT id FROM orders WHERE token = ?", (token,)).fetchone()[0]


def rpc(web, method, params, key=KEY):
    auth = "Basic " + base64.b64encode(f"Paycom:{key}".encode()).decode()
    return web.post("/pay/payme", json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
                    headers={"Authorization": auth}).json()


def pay_payme(web, token, amount, ext):
    acc = {"order_id": str(oid(web, token))}
    assert rpc(web, "CreateTransaction", {"id": ext, "time": 1, "amount": amount * 100, "account": acc})["result"]["state"] == 1
    assert rpc(web, "PerformTransaction", {"id": ext})["result"]["state"] == 2


def test_unpaid_listing_is_invisible_and_payment_puts_it_on_board(web):
    o = new_order(web)
    assert o["status"] == "pending" and {p["provider"] for p in o["pay"]} == {"click", "payme"}
    assert web.get("/api/board").json()["listings"] == []
    pay_payme(web, o["token"], 10000, "p1")
    b = web.get("/api/board").json()
    assert [l["title"] for l in b["listings"]] == ["Chorsu Non"]
    assert b["stats"]["paid"] == 10000 and b["to_first"] == 11000
    assert web.get(f"/api/orders/{o['token']}").json()["rank"] == 1


def test_ranking_totals_ties_and_topups(web):
    a, b = new_order(web, "Alfa", 20000), new_order(web, "Beta", 20000)
    pay_payme(web, a["token"], 20000, "a")
    pay_payme(web, b["token"], 20000, "b")
    titles = lambda: [l["title"] for l in web.get("/api/board").json()["listings"]]
    assert titles() == ["Alfa", "Beta"]  # tie: who paid first stays above
    lid = web.get("/api/board").json()["listings"][1]["id"]
    assert board.price_to_reach(web.conn, 1, lid) == 5000  # needs 1 000 more, but the floor is 5 000
    t = web.post("/api/orders", json={"listing_id": lid, "amount": "5000"}).json()
    pay_payme(web, t["token"], 5000, "t")
    assert titles() == ["Beta", "Alfa"]
    assert board.price_to_reach(web.conn, 1) == 26000


def test_validation_rejects_bad_input(web):
    bad = [
        {"title": "X", "url": "a.uz", "category": "dokon", "amount": "10000"},
        {"title": "Ok nom", "url": "not a url", "category": "dokon", "amount": "10000"},
        {"title": "Ok nom", "url": "a.uz", "category": "zzz", "amount": "10000"},
        {"title": "Ok nom", "url": "a.uz", "category": "dokon", "amount": "9000"},
        {"title": "Ok nom", "url": "a.uz", "category": "dokon", "amount": "10500"},
        {"title": "Mostbet promo", "url": "a.uz", "category": "dokon", "amount": "10000"},
        {"title": "Ok nom", "url": "http://127.0.0.1/x", "category": "dokon", "amount": "10000"},
    ]
    for data in bad:
        r = web.post("/api/orders", json=data)
        assert r.status_code == 400 and r.json()["error"], data
    o = new_order(web, url="https://shop.uz/?utm_source=x&id=5#top")
    row = web.conn.execute("SELECT url FROM listings ORDER BY id DESC").fetchone()
    assert row["url"] == "https://shop.uz/?id=5" and o["status"] == "pending"
    assert board.clean_url("@kanalim") == "https://t.me/kanalim"


def test_payme_rejects_bad_key_wrong_amount_and_double_pay(web):
    o = new_order(web)
    acc = {"order_id": str(oid(web, o["token"]))}
    assert rpc(web, "CheckPerformTransaction", {"amount": 1000000, "account": acc}, key="wrong")["error"]["code"] == -32504
    assert rpc(web, "CheckPerformTransaction", {"amount": 999, "account": acc})["error"]["code"] == -31001
    assert rpc(web, "CheckPerformTransaction", {"amount": 1000000, "account": {"order_id": "999"}})["error"]["code"] == -31050
    assert rpc(web, "CheckPerformTransaction", {"amount": 1000000, "account": acc})["result"] == {"allow": True}
    pay_payme(web, o["token"], 10000, "p1")
    assert rpc(web, "PerformTransaction", {"id": "p1"})["result"]["state"] == 2  # repeat is harmless
    assert web.get("/api/board").json()["stats"]["paid"] == 10000
    assert rpc(web, "CheckPerformTransaction", {"amount": 1000000, "account": acc})["error"]["code"] == -31051
    assert rpc(web, "CancelTransaction", {"id": "p1", "reason": 5})["error"]["code"] == -31007


def test_payme_cancel_before_perform_cancels_order(web):
    o = new_order(web)
    acc = {"order_id": str(oid(web, o["token"]))}
    rpc(web, "CreateTransaction", {"id": "c1", "time": 1, "amount": 1000000, "account": acc})
    assert rpc(web, "CancelTransaction", {"id": "c1", "reason": 3})["result"]["state"] == -1
    assert web.get(f"/api/orders/{o['token']}").json()["status"] == "cancelled"
    assert rpc(web, "PerformTransaction", {"id": "c1"})["error"]["code"] == -31008
    assert web.get("/api/board").json()["listings"] == []


def click_form(order_id, amount, action, prepare_id=""):
    f = {"click_trans_id": "555", "service_id": "77", "click_paydoc_id": "1", "merchant_trans_id": str(order_id),
         "amount": f"{amount:.2f}", "action": str(action), "error": "0", "error_note": "", "sign_time": "2026-12-04 10:00:00"}
    raw = f"{f['click_trans_id']}{f['service_id']}{SECRET}{f['merchant_trans_id']}{prepare_id}{f['amount']}{f['action']}{f['sign_time']}"
    f["sign_string"] = hashlib.md5(raw.encode()).hexdigest()
    if prepare_id:
        f["merchant_prepare_id"] = prepare_id
    return f


def test_click_prepare_complete_and_bad_sign(web):
    o = new_order(web)
    i = oid(web, o["token"])
    bad = click_form(i, 10000, 0)
    bad["sign_string"] = "0" * 32
    assert web.post("/pay/click/prepare", data=bad).json()["error"] == -1
    assert web.post("/pay/click/prepare", data=click_form(i, 5000, 0)).json()["error"] == -2
    prep = web.post("/pay/click/prepare", data=click_form(i, 10000, 0)).json()
    assert prep["error"] == 0
    pid = str(prep["merchant_prepare_id"])
    done = web.post("/pay/click/complete", data=click_form(i, 10000, 1, pid)).json()
    assert done["error"] == 0
    assert web.post("/pay/click/complete", data=click_form(i, 10000, 1, pid)).json()["error"] == -4
    assert web.get("/api/board").json()["stats"]["paid"] == 10000


def test_dev_pay_only_when_enabled_and_pages_render(web, monkeypatch):
    o = new_order(web)
    assert web.get(f"/pay/{o['token']}/dev", follow_redirects=False).status_code == 404
    monkeypatch.setenv("DEV_PAYMENTS", "1")
    assert web.get(f"/pay/{o['token']}/dev", follow_redirects=False).status_code == 303
    page = web.get(f"/buyurtma/{o['token']}").text
    assert "1-o'rinda" in page and "Telegram" in page
    home = web.get("/").text
    assert "Chorsu Non" in home and "Peshqadam" in home
    assert web.get("/qoidalar").status_code == 200
    lid = web.get("/api/board").json()["listings"][0]["id"]
    go = web.get(f"/go/{lid}", follow_redirects=False)
    assert go.status_code == 302 and go.headers["location"] == "https://instagram.com/chorsunon"


def test_admin_requires_password_and_can_hide(web, monkeypatch):
    monkeypatch.setenv("DEV_PAYMENTS", "1")
    o = new_order(web)
    web.get(f"/pay/{o['token']}/dev")
    assert web.get("/admin").status_code == 401
    assert web.get("/admin", auth=("admin", "nope")).status_code == 401
    assert "Chorsu Non" in web.get("/admin", auth=("admin", "adminpass")).text
    lid = web.get("/api/board").json()["listings"][0]["id"]
    web.post(f"/admin/listings/{lid}", data={"action": "hide"}, auth=("admin", "adminpass"))
    assert web.get("/api/board").json()["listings"] == []


def test_leader_announcement(monkeypatch, tmp_path):
    from peshqadam import notify
    sent = []
    monkeypatch.setattr(notify, "send", sent.append)
    conn = db.connect(tmp_path / "n.db")
    a = board.create_new(conn, {"title": "Alfa", "url": "a.uz", "category": "it", "amount": "10000"})
    notify.on_paid(board.mark_paid(conn, a["id"], "test"))
    b = board.create_new(conn, {"title": "Beta", "url": "b.uz", "category": "it", "amount": "11000"})
    notify.on_paid(board.mark_paid(conn, b["id"], "test"))
    assert len(sent) == 2 and "Beta" in sent[1] and "Alfa ikkinchi" in sent[1] and "12 000" in sent[1]
    assert board.mark_paid(conn, b["id"], "test") is None  # a second callback adds nothing
