"""Payme and Click: an invoice turns paid only on a correct, authenticated callback with the right so'm amount."""
import base64

from fastapi.testclient import TestClient

from factory import billing, db, payments, site_app

KEY = "test-payme-key"
CLICK_SECRET = "click-secret"


def setup(tmp_path, monkeypatch, plan="starter"):
    monkeypatch.setenv("PAYME_MERCHANT_ID", "m123")
    monkeypatch.setenv("PAYME_KEY", KEY)
    monkeypatch.setenv("CLICK_SERVICE_ID", "77")
    monkeypatch.setenv("CLICK_MERCHANT_ID", "88")
    monkeypatch.setenv("CLICK_SECRET_KEY", CLICK_SECRET)
    monkeypatch.setenv("UZUM_SERVICE_ID", "501")
    monkeypatch.setenv("UZUM_LOGIN", "uzum")
    monkeypatch.setenv("UZUM_PASSWORD", "uzum-pass")
    monkeypatch.setenv("KASPI_ENABLED", "1")
    monkeypatch.setenv("KASPI_ALLOWED_IPS", "testclient")  # TestClient's address
    monkeypatch.delenv("KASPI_TRUST_PROXY", raising=False)
    app =site_app.create_site(db_path=tmp_path / "t.db", files_root=tmp_path, run_in_thread=False, secret=b"k" * 32)
    web = TestClient(app)
    web.post("/signup?lang=en", data={"name": "Ali", "email": "ali@example.com", "password": "longpassword", "plan": plan})
    conn = db.connect(tmp_path / "t.db")
    inv = conn.execute("SELECT id FROM invoices WHERE status = 'unpaid'").fetchone()[0]
    return web, conn, inv


def rpc(web, method, params, key=KEY, rid=1):
    auth = "Basic " + base64.b64encode(f"Paycom:{key}".encode()).decode()
    return web.post("/pay/payme", json={"jsonrpc": "2.0", "id": rid, "method": method, "params": params},
                    headers={"Authorization": auth}).json()


def status(conn, inv):
    return conn.execute("SELECT status FROM invoices WHERE id = ?", (inv,)).fetchone()[0]


def test_payme_full_flow_marks_invoice_paid(tmp_path, monkeypatch):
    web, conn, inv = setup(tmp_path, monkeypatch)
    amount = 129000 * 100
    acc = {"order_id": str(inv)}
    assert rpc(web, "CheckPerformTransaction", {"amount": amount, "account": acc})["result"] == {"allow": True}
    created = rpc(web, "CreateTransaction", {"id": "p1", "time": 1, "amount": amount, "account": acc})["result"]
    assert created["state"] == 1
    assert rpc(web, "CreateTransaction", {"id": "p1", "time": 1, "amount": amount, "account": acc})["result"]["state"] == 1
    assert status(conn, inv) == "unpaid"
    assert rpc(web, "PerformTransaction", {"id": "p1"})["result"]["state"] == 2
    assert status(conn, inv) == "paid"
    assert rpc(web, "PerformTransaction", {"id": "p1"})["result"]["state"] == 2  # repeat is harmless
    assert conn.execute("SELECT COUNT(*) FROM payments WHERE method = 'payme'").fetchone()[0] == 1
    assert billing.current_subscription(conn, 1)["status"] == "active"
    assert rpc(web, "CheckTransaction", {"id": "p1"})["result"]["state"] == 2
    assert rpc(web, "CancelTransaction", {"id": "p1", "reason": 5})["error"]["code"] == -31007


def test_payme_rejects_bad_key_wrong_amount_and_unknown_invoice(tmp_path, monkeypatch):
    web, conn, inv = setup(tmp_path, monkeypatch)
    acc = {"order_id": str(inv)}
    assert rpc(web, "CheckPerformTransaction", {"amount": 12900000, "account": acc}, key="wrong")["error"]["code"] == -32504
    assert rpc(web, "CheckPerformTransaction", {"amount": 100, "account": acc})["error"]["code"] == -31001
    assert rpc(web, "CheckPerformTransaction", {"amount": 100, "account": {"order_id": "999"}})["error"]["code"] == -31050
    assert rpc(web, "PerformTransaction", {"id": "nope"})["error"]["code"] == -31003
    assert status(conn, inv) == "unpaid"


def test_payme_cancel_before_paid_and_second_transaction_blocked(tmp_path, monkeypatch):
    web, conn, inv = setup(tmp_path, monkeypatch)
    p = {"amount": 12900000, "account": {"order_id": str(inv)}, "time": 1}
    rpc(web, "CreateTransaction", {"id": "a", **p})
    assert rpc(web, "CreateTransaction", {"id": "b", **p})["error"]["code"] == -31050
    assert rpc(web, "CancelTransaction", {"id": "a", "reason": 3})["result"]["state"] == -1
    assert rpc(web, "PerformTransaction", {"id": "a"})["error"]["code"] == -31008
    assert status(conn, inv) == "unpaid"


def click_form(inv, action, trans="555", amount="129000.00", prepare_id="", secret=CLICK_SECRET, error="0"):
    f = {"click_trans_id": trans, "service_id": "77", "click_paydoc_id": "1", "merchant_trans_id": str(inv),
         "amount": amount, "action": str(action), "error": error, "error_note": "", "sign_time": "2026-12-02 10:00:00"}
    if action == 1:
        f["merchant_prepare_id"] = str(prepare_id)
    import hashlib
    raw = f"{trans}77{secret}{inv}{prepare_id if action == 1 else ''}{amount}{action}{f['sign_time']}"
    f["sign_string"] = hashlib.md5(raw.encode()).hexdigest()
    return f


def test_click_prepare_complete_marks_paid(tmp_path, monkeypatch):
    web, conn, inv = setup(tmp_path, monkeypatch)
    r = web.post("/pay/click/prepare", data=click_form(inv, 0)).json()
    assert r["error"] == 0
    assert status(conn, inv) == "unpaid"
    r = web.post("/pay/click/complete", data=click_form(inv, 1, prepare_id=r["merchant_prepare_id"])).json()
    assert r["error"] == 0
    assert status(conn, inv) == "paid"
    assert web.post("/pay/click/prepare", data=click_form(inv, 0, trans="556")).json()["error"] == -4


def test_click_rejects_bad_sign_and_wrong_amount(tmp_path, monkeypatch):
    web, conn, inv = setup(tmp_path, monkeypatch)
    assert web.post("/pay/click/prepare", data=click_form(inv, 0, secret="guess")).json()["error"] == -1
    assert web.post("/pay/click/prepare", data=click_form(inv, 0, amount="1000.00")).json()["error"] == -2
    r = web.post("/pay/click/prepare", data=click_form(inv, 0)).json()
    bad = web.post("/pay/click/complete", data=click_form(inv, 1, prepare_id=r["merchant_prepare_id"], error="-5017")).json()
    assert bad["error"] == -9
    assert status(conn, inv) == "unpaid"


def test_billing_page_shows_click_and_payme_and_redirects(tmp_path, monkeypatch):
    web, conn, inv = setup(tmp_path, monkeypatch)
    page = web.get("/app/billing?lang=uz").text
    assert "129 000 so‘m" in page and f"/app/billing/go/{inv}/click" in page and f"/app/billing/go/{inv}/payme" in page
    r = web.get(f"/app/billing/go/{inv}/payme", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("https://checkout.test.paycom.uz/")
    decoded = base64.b64decode(r.headers["location"].rsplit("/", 1)[1]).decode()
    assert f"ac.order_id={inv}" in decoded and "a=12900000" in decoded
    r = web.get(f"/app/billing/go/{inv}/click", follow_redirects=False)
    assert "my.click.uz/services/pay" in r.headers["location"] and "amount=129000.00" in r.headers["location"]


def test_other_client_cannot_open_pay_link(tmp_path, monkeypatch):
    web, conn, inv = setup(tmp_path, monkeypatch)
    other = TestClient(web.app)
    other.post("/signup?lang=en", data={"name": "Bob", "email": "bob@example.com", "password": "longpassword", "plan": "trial"})
    assert other.get(f"/app/billing/go/{inv}/payme", follow_redirects=False).status_code == 404


def uzum(web, op, body, pwd="uzum-pass"):
    auth = "Basic " + base64.b64encode(f"uzum:{pwd}".encode()).decode()
    return web.post(f"/pay/uzum/{op}", json={"serviceId": 501, "timestamp": 1, **body}, headers={"Authorization": auth}).json()


def test_uzum_full_flow(tmp_path, monkeypatch):
    web, conn, inv = setup(tmp_path, monkeypatch)
    acc = {"account": {"value": str(inv)}}
    assert uzum(web, "check", {"params": acc})["status"] == "OK"
    assert uzum(web, "create", {"transId": "u1", "params": acc, "amount": 12900000})["status"] == "CREATED"
    assert uzum(web, "create", {"transId": "u1", "params": acc, "amount": 12900000})["errorCode"] == 10010
    assert status(conn, inv) == "unpaid"
    assert uzum(web, "confirm", {"transId": "u1"})["status"] == "CONFIRMED"
    assert status(conn, inv) == "paid"
    assert uzum(web, "confirm", {"transId": "u1"})["errorCode"] == 10016
    assert uzum(web, "status", {"transId": "u1"})["status"] == "CONFIRMED"
    assert uzum(web, "reverse", {"transId": "u1"})["errorCode"] == 10017
    assert conn.execute("SELECT COUNT(*) FROM payments WHERE method = 'uzum'").fetchone()[0] == 1


def test_uzum_rejects_bad_auth_service_amount_and_reverse_before_confirm(tmp_path, monkeypatch):
    web, conn, inv = setup(tmp_path, monkeypatch)
    acc = {"account": {"value": str(inv)}}
    assert uzum(web, "check", {"params": acc}, pwd="guess")["errorCode"] == 10001
    auth = "Basic " + base64.b64encode(b"uzum:uzum-pass").decode()
    assert web.post("/pay/uzum/check", json={"serviceId": 999, "params": acc},
                    headers={"Authorization": auth}).json()["errorCode"] == 10006
    assert uzum(web, "check", {"params": {"account": {"value": "999"}}})["errorCode"] == 10007
    assert uzum(web, "create", {"transId": "u2", "params": acc, "amount": 100})["errorCode"] == 10011
    uzum(web, "create", {"transId": "u3", "params": acc, "amount": 12900000})
    assert uzum(web, "reverse", {"transId": "u3"})["status"] == "REVERSED"
    assert uzum(web, "confirm", {"transId": "u3"})["errorCode"] == 10015
    assert status(conn, inv) == "unpaid"


def kaspi(web, **q):
    return web.get("/pay/kaspi", params=q)


def test_kaspi_check_pay_and_repeat(tmp_path, monkeypatch):
    web, conn, inv = setup(tmp_path, monkeypatch)
    r = kaspi(web, command="check", txn_id="100", account=str(inv), sum="0.00").json()
    assert r["result"] == 0 and r["sum"] == 4990.0
    assert kaspi(web, command="check", txn_id="101", account="999", sum="0.00").json()["result"] == 1
    assert kaspi(web, command="pay", txn_id="102", account=str(inv), sum="10.00", txn_date="20261202100000").json()["result"] == 5
    r = kaspi(web, command="pay", txn_id="103", account=str(inv), sum="4990.00", txn_date="20261202100000").json()
    assert r["result"] == 0 and r["prv_txn_id"]
    assert status(conn, inv) == "paid"
    again = kaspi(web, command="pay", txn_id="103", account=str(inv), sum="4990.00", txn_date="20261202100000").json()
    assert again["result"] == 0 and again["prv_txn_id"] == r["prv_txn_id"]
    assert conn.execute("SELECT COUNT(*) FROM payments WHERE method = 'kaspi'").fetchone()[0] == 1
    assert kaspi(web, command="check", txn_id="104", account=str(inv), sum="0.00").json()["result"] == 5


def test_kaspi_only_from_kaspi_ip(tmp_path, monkeypatch):
    web, conn, inv = setup(tmp_path, monkeypatch)
    monkeypatch.setenv("KASPI_ALLOWED_IPS", "194.187.247.152")
    assert kaspi(web, command="pay", txn_id="1", account=str(inv), sum="4990.00").status_code == 403
    monkeypatch.setenv("KASPI_TRUST_PROXY", "1")  # behind nginx: X-Real-IP set by our own proxy
    r = web.get("/pay/kaspi", params={"command": "check", "txn_id": "2", "account": str(inv)},
                headers={"X-Real-IP": "194.187.247.152"})
    assert r.json()["result"] == 0
    assert status(conn, inv) == "unpaid"


def test_billing_page_shows_uzum_and_kaspi_instructions(tmp_path, monkeypatch):
    web, conn, inv = setup(tmp_path, monkeypatch)
    page = web.get("/app/billing?lang=ru").text
    assert "Uzum Bank" in page and "Kaspi" in page and "4 990 ₸" in page and f"<b>{inv}</b>" in page
    assert web.get(f"/app/billing/go/{inv}/kaspi", follow_redirects=False).status_code == 400


def test_without_keys_only_test_button(tmp_path, monkeypatch):
    for k in ("PAYME_MERCHANT_ID", "PAYME_KEY", "CLICK_SERVICE_ID", "CLICK_MERCHANT_ID", "CLICK_SECRET_KEY",
              "UZUM_SERVICE_ID", "UZUM_LOGIN", "UZUM_PASSWORD", "KASPI_ENABLED"):
        monkeypatch.delenv(k, raising=False)
    assert payments.providers() == []
    app = site_app.create_site(db_path=tmp_path / "t.db", files_root=tmp_path, run_in_thread=False, secret=b"k" * 32)
    web = TestClient(app)
    web.post("/signup?lang=en", data={"name": "Ali", "email": "ali@example.com", "password": "longpassword", "plan": "starter"})
    page = web.get("/app/billing").text
    assert "/app/billing/go/" not in page and "/app/billing/pay/" in page
    assert web.post("/pay/click/prepare", data={"action": "0"}).json()["error"] == -8
