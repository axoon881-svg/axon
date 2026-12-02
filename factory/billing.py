"""Subscriptions, invoices, payments and payables.

Money in  = payments from clients (they settle invoices).
Receivable = invoices not paid yet (clients owe you).
Payable    = bills you have to pay (you owe someone).

Real card payments need a payment provider account (Payme, Click, Stripe...). Until one is connected,
payments are recorded as 'test' (demo button) or confirmed by hand by the owner (bank transfer, cash).
This module never takes real money and never stores card numbers.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from . import db

CURRENCY = "USD"
TRIAL_DAYS = 14
INVOICE_DUE_DAYS = 7


@dataclass(frozen=True)
class Plan:
    key: str
    name: str
    price: float          # per month
    max_agents: int       # 0 = unlimited
    max_businesses: int
    blurb: str
    features: tuple[str, ...]


PLANS: dict[str, Plan] = {
    "trial": Plan("trial", "Free trial", 0, 2, 1, f"{TRIAL_DAYS} days to try it",
                  ("1 business", "Up to 2 agents", "Drafts only, you approve")),
    # Prices in USD (invoices). Local so'm/tenge prices shown on the site live in site/content.yaml -> prices.
    "starter": Plan("starter", "Starter", 10, 3, 1, "For one small business",
                    ("1 business", "Up to 3 agents", "Lead finder, inbox replies, outreach drafts", "Email support")),
    "business": Plan("business", "Business", 19, 6, 3, "For a growing team",
                     ("Up to 3 businesses", "Up to 6 agents", "All agents incl. SMM and market research",
                      "4 languages: EN, RU, TR, UZ", "Priority support")),
    "pro": Plan("pro", "Pro", 29, 0, 10, "For agencies and multi-branch",
                ("Up to 10 businesses", "Unlimited agents", "Custom agents and templates", "Onboarding call")),
}
PAID_PLANS = ("starter", "business", "pro")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(d: datetime) -> str:
    return d.isoformat(timespec="seconds")


def current_subscription(conn: sqlite3.Connection, client_id: int) -> sqlite3.Row | None:
    return conn.execute("""SELECT * FROM subscriptions WHERE client_id = ? AND status != 'cancelled'
                           ORDER BY id DESC LIMIT 1""", (client_id,)).fetchone()


def start_trial(conn: sqlite3.Connection, client_id: int) -> int:
    if conn.execute("SELECT 1 FROM subscriptions WHERE client_id = ?", (client_id,)).fetchone():
        raise ValueError("The free trial is only for new accounts.")
    now = _now()
    cur = conn.execute("""INSERT INTO subscriptions (client_id, plan, price, currency, status, started_at, renews_at)
                          VALUES (?, 'trial', 0, ?, 'trialing', ?, ?)""",
                       (client_id, CURRENCY, _iso(now), _iso(now + timedelta(days=TRIAL_DAYS))))
    conn.commit()
    db.log_action(conn, "billing", "trial_started", {"client_id": client_id})
    return cur.lastrowid


def choose_plan(conn: sqlite3.Connection, client_id: int, plan_key: str) -> int:
    """Switch to a paid plan: cancels the current subscription and issues the first invoice. Returns invoice id."""
    if plan_key not in PAID_PLANS:
        raise ValueError("Unknown plan.")
    plan = PLANS[plan_key]
    now = _now()
    old = current_subscription(conn, client_id)
    if old:
        conn.execute("UPDATE subscriptions SET status = 'cancelled' WHERE id = ?", (old["id"],))
        conn.execute("UPDATE invoices SET status = 'void' WHERE subscription_id = ? AND status = 'unpaid'", (old["id"],))
    cur = conn.execute("""INSERT INTO subscriptions (client_id, plan, price, currency, status, started_at, renews_at)
                          VALUES (?, ?, ?, ?, 'pending_payment', ?, ?)""",
                       (client_id, plan_key, plan.price, CURRENCY, _iso(now), _iso(now + timedelta(days=30))))
    sub_id = cur.lastrowid
    invoice_id = _issue_invoice(conn, client_id, sub_id, plan, now)
    conn.commit()
    db.log_action(conn, "billing", "plan_chosen", {"client_id": client_id, "plan": plan_key, "invoice_id": invoice_id})
    return invoice_id


def _issue_invoice(conn: sqlite3.Connection, client_id: int, sub_id: int, plan: Plan, period_start: datetime) -> int:
    period_end = period_start + timedelta(days=30)
    cur = conn.execute("""INSERT INTO invoices (client_id, subscription_id, description, amount, currency, status, issued_at, due_at)
                          VALUES (?, ?, ?, ?, ?, 'unpaid', ?, ?)""",
                       (client_id, sub_id, f"{plan.name} plan, {period_start:%d %b} – {period_end:%d %b %Y}",
                        plan.price, CURRENCY, _iso(period_start), _iso(period_start + timedelta(days=INVOICE_DUE_DAYS))))
    return cur.lastrowid


def record_payment(conn: sqlite3.Connection, invoice_id: int, method: str, reference: str = "",
                   recorded_by: str = "system") -> int:
    """Mark an invoice paid and activate its subscription. method: test | bank_transfer | cash | card_provider | payme | click."""
    inv = conn.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
    if inv is None:
        raise ValueError("Invoice not found.")
    if inv["status"] != "unpaid":
        raise ValueError(f"This invoice is already {inv['status']}.")
    if method not in ("test", "bank_transfer", "cash", "card_provider", "payme", "click", "uzum", "kaspi"):
        raise ValueError("Unknown payment method.")
    cur = conn.execute("""INSERT INTO payments (client_id, invoice_id, amount, currency, method, reference, received_at, recorded_by)
                          VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                       (inv["client_id"], invoice_id, inv["amount"], inv["currency"], method, reference.strip()[:120],
                        db.now(), recorded_by))
    conn.execute("UPDATE invoices SET status = 'paid', paid_at = ? WHERE id = ?", (db.now(), invoice_id))
    if inv["subscription_id"]:
        conn.execute("UPDATE subscriptions SET status = 'active' WHERE id = ? AND status IN ('pending_payment', 'past_due')",
                     (inv["subscription_id"],))
    conn.commit()
    db.log_action(conn, recorded_by, "payment_recorded", {"invoice_id": invoice_id, "amount": inv["amount"], "method": method})
    return cur.lastrowid


def run_billing_cycle(conn: sqlite3.Connection, now: datetime | None = None) -> dict[str, int]:
    """Renew subscriptions whose period ended (new invoice) and mark overdue ones past_due. Safe to call often."""
    now = now or _now()
    renewed = overdue = expired = 0
    for sub in conn.execute("SELECT * FROM subscriptions WHERE status IN ('active', 'past_due', 'trialing')").fetchall():
        renews_at = datetime.fromisoformat(sub["renews_at"])
        if sub["status"] == "trialing":
            if renews_at <= now:
                conn.execute("UPDATE subscriptions SET status = 'cancelled' WHERE id = ?", (sub["id"],))
                expired += 1
            continue
        if renews_at <= now and sub["status"] == "active":
            plan = PLANS[sub["plan"]]
            _issue_invoice(conn, sub["client_id"], sub["id"], plan, renews_at)
            conn.execute("UPDATE subscriptions SET renews_at = ? WHERE id = ?",
                         (_iso(renews_at + timedelta(days=30)), sub["id"]))
            renewed += 1
    for inv in conn.execute("""SELECT i.id, i.subscription_id FROM invoices i WHERE i.status = 'unpaid' AND i.due_at < ?""",
                            (_iso(now),)).fetchall():
        if inv["subscription_id"]:
            n = conn.execute("UPDATE subscriptions SET status = 'past_due' WHERE id = ? AND status = 'active'",
                             (inv["subscription_id"],)).rowcount
            overdue += n
    conn.commit()
    if renewed or overdue or expired:
        db.log_action(conn, "billing", "billing_cycle", {"renewed": renewed, "past_due": overdue, "trials_ended": expired})
    return {"renewed": renewed, "past_due": overdue, "trials_ended": expired}


def entitlement(conn: sqlite3.Connection, client_id: int) -> dict[str, Any]:
    """What the client may do right now under their subscription."""
    sub = current_subscription(conn, client_id)
    agents = conn.execute("""SELECT COUNT(*) FROM agents a JOIN businesses b ON b.id = a.business_id
                             WHERE b.client_id = ?""", (client_id,)).fetchone()[0]
    businesses = conn.execute("SELECT COUNT(*) FROM businesses WHERE client_id = ?", (client_id,)).fetchone()[0]
    if sub is None or sub["status"] not in ("trialing", "active"):
        return {"plan": PLANS[sub["plan"]] if sub else None, "status": sub["status"] if sub else "none",
                "active": False, "agents": agents, "businesses": businesses, "agents_left": 0, "businesses_left": 0}
    plan = PLANS[sub["plan"]]
    agents_left = 10**6 if plan.max_agents == 0 else max(0, plan.max_agents - agents)
    return {"plan": plan, "status": sub["status"], "active": True, "agents": agents, "businesses": businesses,
            "agents_left": agents_left, "businesses_left": max(0, plan.max_businesses - businesses),
            "renews_at": sub["renews_at"]}


# ---------------------------------------------------------------- owner's view

def add_payable(conn: sqlite3.Connection, vendor: str, amount: float, due_at: str, description: str = "") -> int:
    if not vendor.strip() or amount <= 0:
        raise ValueError("Vendor and a positive amount are required.")
    cur = conn.execute("""INSERT INTO payables (vendor, description, amount, currency, status, due_at, created_at)
                          VALUES (?, ?, ?, ?, 'unpaid', ?, ?)""",
                       (vendor.strip(), description.strip(), round(amount, 2), CURRENCY, due_at, db.now()))
    conn.commit()
    db.log_action(conn, "owner", "payable_added", {"payable_id": cur.lastrowid, "amount": amount})
    return cur.lastrowid


def pay_payable(conn: sqlite3.Connection, payable_id: int) -> None:
    n = conn.execute("UPDATE payables SET status = 'paid', paid_at = ? WHERE id = ? AND status = 'unpaid'",
                     (db.now(), payable_id)).rowcount
    conn.commit()
    if not n:
        raise ValueError("Bill not found or already paid.")
    db.log_action(conn, "owner", "payable_paid", {"payable_id": payable_id})


def summary(conn: sqlite3.Connection) -> dict[str, Any]:
    month_start = _now().replace(day=1, hour=0, minute=0, second=0, microsecond=0).isoformat(timespec="seconds")
    one = lambda sql, *a: conn.execute(sql, a).fetchone()[0] or 0  # noqa: E731
    clients = conn.execute("""
        SELECT c.id, c.name, c.company, c.email,
               (SELECT plan FROM subscriptions s WHERE s.client_id = c.id AND s.status != 'cancelled' ORDER BY s.id DESC LIMIT 1) AS plan,
               (SELECT status FROM subscriptions s WHERE s.client_id = c.id AND s.status != 'cancelled' ORDER BY s.id DESC LIMIT 1) AS sub_status,
               COALESCE((SELECT SUM(amount) FROM invoices i WHERE i.client_id = c.id AND i.status != 'void'), 0) AS invoiced,
               COALESCE((SELECT SUM(amount) FROM payments p WHERE p.client_id = c.id), 0) AS paid,
               COALESCE((SELECT SUM(amount) FROM invoices i WHERE i.client_id = c.id AND i.status = 'unpaid'), 0) AS owes,
               COALESCE((SELECT SUM(amount) FROM invoices i WHERE i.client_id = c.id AND i.status = 'unpaid'
                         AND i.due_at < ?), 0) AS overdue
        FROM clients c ORDER BY owes DESC, c.name""", (_iso(_now()),)).fetchall()
    return {
        "mrr": one("SELECT SUM(price) FROM subscriptions WHERE status = 'active'"),
        "received_month": one("SELECT SUM(amount) FROM payments WHERE received_at >= ?", month_start),
        "received_total": one("SELECT SUM(amount) FROM payments"),
        "receivable": one("SELECT SUM(amount) FROM invoices WHERE status = 'unpaid'"),
        "overdue": one("SELECT SUM(amount) FROM invoices WHERE status = 'unpaid' AND due_at < ?", _iso(_now())),
        "payable": one("SELECT SUM(amount) FROM payables WHERE status = 'unpaid'"),
        "paid_out_month": one("SELECT SUM(amount) FROM payables WHERE status = 'paid' AND paid_at >= ?", month_start),
        "active_subs": one("SELECT COUNT(*) FROM subscriptions WHERE status = 'active'"),
        "trials": one("SELECT COUNT(*) FROM subscriptions WHERE status = 'trialing'"),
        "clients": clients,
        "invoices": conn.execute("""SELECT i.*, c.name AS client_name FROM invoices i JOIN clients c ON c.id = i.client_id
                                    ORDER BY i.id DESC LIMIT 50""").fetchall(),
        "payments": conn.execute("""SELECT p.*, c.name AS client_name FROM payments p JOIN clients c ON c.id = p.client_id
                                    ORDER BY p.id DESC LIMIT 50""").fetchall(),
        "payables": conn.execute("SELECT * FROM payables ORDER BY status DESC, due_at LIMIT 50").fetchall(),
        "currency": CURRENCY,
    }
