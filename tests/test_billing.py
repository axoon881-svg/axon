from datetime import datetime, timedelta, timezone

import pytest

from factory import accounts, billing, db


@pytest.fixture
def conn(tmp_path):
    return db.connect(tmp_path / "t.db")


def test_passwords_are_hashed_and_verified():
    h = accounts.hash_password("correct horse")
    assert "correct horse" not in h and h.startswith("pbkdf2$")
    assert accounts.verify_password("correct horse", h)
    assert not accounts.verify_password("wrong", h)
    assert not accounts.verify_password("x", "garbage")


def test_session_cookie_signed_and_expires():
    secret = b"s" * 32
    token = accounts.make_session(7, secret, now=1_000)
    assert accounts.read_session(token, secret, now=2_000) == 7
    assert accounts.read_session(token, b"other" * 8, now=2_000) is None              # wrong key
    assert accounts.read_session(token + "x", secret, now=2_000) is None              # tampered
    assert accounts.read_session(token, secret, now=1_000 + 15 * 86400) is None       # expired
    assert accounts.read_session(None, secret) is None


def test_client_signup_rules(conn):
    cid = accounts.create_client(conn, "Aziz", "Aziz@Example.com", "Nukus Coffee", "longpassword")
    assert accounts.authenticate(conn, "aziz@example.com", "longpassword") == cid
    assert accounts.authenticate(conn, "aziz@example.com", "nope") is None
    with pytest.raises(accounts.AccountError, match="already exists"):
        accounts.create_client(conn, "A", "aziz@example.com", "", "longpassword")
    with pytest.raises(accounts.AccountError, match="8 characters"):
        accounts.create_client(conn, "B", "b@example.com", "", "short")
    with pytest.raises(accounts.AccountError, match="valid email"):
        accounts.create_client(conn, "C", "not-an-email", "", "longpassword")


def test_trial_then_paid_plan_then_payment(conn):
    cid = accounts.create_client(conn, "Aziz", "a@example.com", "Cafe", "longpassword")
    billing.start_trial(conn, cid)
    ent = billing.entitlement(conn, cid)
    assert ent["active"] and ent["plan"].key == "trial" and ent["agents_left"] == 2
    with pytest.raises(ValueError):
        billing.start_trial(conn, cid)                                                # only once

    inv = billing.choose_plan(conn, cid, "business")
    ent = billing.entitlement(conn, cid)
    assert not ent["active"] and ent["status"] == "pending_payment"                   # pay first
    s = billing.summary(conn)
    assert s["receivable"] == 19 and s["mrr"] == 0

    billing.record_payment(conn, inv, "test", recorded_by="client")
    ent = billing.entitlement(conn, cid)
    assert ent["active"] and ent["plan"].key == "business" and ent["agents_left"] == 6
    s = billing.summary(conn)
    assert s["receivable"] == 0 and s["mrr"] == 19 and s["received_total"] == 19
    row = s["clients"][0]
    assert (row["invoiced"], row["paid"], row["owes"]) == (19, 19, 0)
    with pytest.raises(ValueError, match="already paid"):
        billing.record_payment(conn, inv, "test")


def test_switching_plan_voids_unpaid_invoice(conn):
    cid = accounts.create_client(conn, "B", "b@example.com", "", "longpassword")
    first = billing.choose_plan(conn, cid, "starter")
    billing.choose_plan(conn, cid, "pro")
    statuses = dict(conn.execute("SELECT id, status FROM invoices").fetchall())
    assert statuses[first] == "void"
    assert billing.summary(conn)["receivable"] == 29


def test_billing_cycle_renews_and_flags_overdue(conn):
    cid = accounts.create_client(conn, "C", "c@example.com", "", "longpassword")
    inv = billing.choose_plan(conn, cid, "starter")
    billing.record_payment(conn, inv, "bank_transfer", "TX-1", recorded_by="owner")
    later = datetime.now(timezone.utc) + timedelta(days=31)
    assert billing.run_billing_cycle(conn, now=later)["renewed"] == 1
    assert conn.execute("SELECT COUNT(*) FROM invoices WHERE status = 'unpaid'").fetchone()[0] == 1
    much_later = later + timedelta(days=10)                                            # renewal invoice now overdue
    assert billing.run_billing_cycle(conn, now=much_later)["past_due"] == 1
    assert billing.entitlement(conn, cid)["active"] is False


def test_trial_expires(conn):
    cid = accounts.create_client(conn, "D", "d@example.com", "", "longpassword")
    billing.start_trial(conn, cid)
    billing.run_billing_cycle(conn, now=datetime.now(timezone.utc) + timedelta(days=15))
    assert billing.entitlement(conn, cid)["active"] is False


def test_payables(conn):
    pid = billing.add_payable(conn, "Hosting Co", 25, "2026-12-15", "Server")
    assert billing.summary(conn)["payable"] == 25
    billing.pay_payable(conn, pid)
    assert billing.summary(conn)["payable"] == 0
    with pytest.raises(ValueError):
        billing.pay_payable(conn, pid)
    with pytest.raises(ValueError):
        billing.add_payable(conn, "", 10, "2026-12-15")
