"""SQLite storage: businesses, agents, runs, outputs, approvals and the action log."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import get_settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS businesses (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    slug        TEXT NOT NULL UNIQUE,
    name        TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    goals       TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agents (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    business_id INTEGER NOT NULL REFERENCES businesses(id),
    slug        TEXT NOT NULL,
    name        TEXT NOT NULL,
    role        TEXT NOT NULL DEFAULT '',
    config_path TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT 'stopped',   -- stopped | running
    created_at  TEXT NOT NULL,
    UNIQUE (business_id, slug)
);

CREATE TABLE IF NOT EXISTS runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    agent_id    INTEGER NOT NULL REFERENCES agents(id),
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    status      TEXT NOT NULL DEFAULT 'running',   -- running | done | failed
    summary     TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS outputs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id      INTEGER NOT NULL REFERENCES runs(id),
    kind        TEXT NOT NULL,                     -- leads | proposal | reply | report ...
    path        TEXT NOT NULL DEFAULT '',
    content     TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL
);

-- Anything outbound (emails, messages to clients, payments) waits here for a human.
CREATE TABLE IF NOT EXISTS approvals (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id      INTEGER REFERENCES runs(id),
    kind        TEXT NOT NULL,                     -- email | message | payment
    payload     TEXT NOT NULL,                     -- JSON
    status      TEXT NOT NULL DEFAULT 'pending',   -- pending | approved | rejected
    created_at  TEXT NOT NULL,
    decided_at  TEXT
);

-- Client accounts (people who buy agents through the website).
CREATE TABLE IF NOT EXISTS clients (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT NOT NULL,
    email         TEXT NOT NULL UNIQUE,
    company       TEXT NOT NULL DEFAULT '',
    password_hash TEXT NOT NULL,
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS subscriptions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id   INTEGER NOT NULL REFERENCES clients(id),
    plan        TEXT NOT NULL,                      -- trial | starter | business | pro
    price       REAL NOT NULL DEFAULT 0,            -- per month
    currency    TEXT NOT NULL DEFAULT 'USD',
    status      TEXT NOT NULL,                      -- trialing | pending_payment | active | past_due | cancelled
    started_at  TEXT NOT NULL,
    renews_at   TEXT NOT NULL
);

-- Money owed TO you (receivables).
CREATE TABLE IF NOT EXISTS invoices (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id       INTEGER NOT NULL REFERENCES clients(id),
    subscription_id INTEGER REFERENCES subscriptions(id),
    description     TEXT NOT NULL,
    amount          REAL NOT NULL,
    currency        TEXT NOT NULL DEFAULT 'USD',
    status          TEXT NOT NULL DEFAULT 'unpaid', -- unpaid | paid | void
    issued_at       TEXT NOT NULL,
    due_at          TEXT NOT NULL,
    paid_at         TEXT
);

-- Money received.
CREATE TABLE IF NOT EXISTS payments (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id   INTEGER NOT NULL REFERENCES clients(id),
    invoice_id  INTEGER REFERENCES invoices(id),
    amount      REAL NOT NULL,
    currency    TEXT NOT NULL DEFAULT 'USD',
    method      TEXT NOT NULL,                      -- test | bank_transfer | cash | card_provider
    reference   TEXT NOT NULL DEFAULT '',
    received_at TEXT NOT NULL,
    recorded_by TEXT NOT NULL DEFAULT 'system'
);

-- Money YOU owe (payables): hosting, contractors, API costs...
CREATE TABLE IF NOT EXISTS payables (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    vendor      TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    amount      REAL NOT NULL,
    currency    TEXT NOT NULL DEFAULT 'USD',
    status      TEXT NOT NULL DEFAULT 'unpaid',     -- unpaid | paid
    due_at      TEXT NOT NULL,
    paid_at     TEXT,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS setup_requests (               -- "We set it up for you" orders from the website
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    contact     TEXT NOT NULL,                     -- phone or Telegram @username
    business    TEXT NOT NULL DEFAULT '',
    message     TEXT NOT NULL DEFAULT '',
    lang        TEXT NOT NULL DEFAULT 'en',
    status      TEXT NOT NULL DEFAULT 'new',       -- new | contacted | done
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS business_settings (            -- automation switches the owner controls in the portal
    business_id  INTEGER PRIMARY KEY REFERENCES businesses(id),
    autorun      INTEGER NOT NULL DEFAULT 1,       -- daily/weekly agents run by themselves at 09:00
    report       INTEGER NOT NULL DEFAULT 1,       -- evening report in Telegram at 20:00
    last_report  TEXT NOT NULL DEFAULT ''          -- local date of the last report sent
);

CREATE TABLE IF NOT EXISTS business_knowledge (           -- the owner's facts every agent may use: prices, FAQ, contacts, rules
    business_id  INTEGER PRIMARY KEY REFERENCES businesses(id),
    prices       TEXT NOT NULL DEFAULT '',
    faq          TEXT NOT NULL DEFAULT '',
    contacts     TEXT NOT NULL DEFAULT '',
    rules        TEXT NOT NULL DEFAULT '',
    updated_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS telegram_bots (                -- a business's own Telegram bot (token from @BotFather)
    business_id    INTEGER PRIMARY KEY REFERENCES businesses(id),
    token          TEXT NOT NULL,
    username       TEXT NOT NULL DEFAULT '',
    link_code      TEXT NOT NULL,                  -- owner opens t.me/<bot>?start=<code> once to receive drafts
    owner_chat_id  INTEGER,
    lang           TEXT NOT NULL DEFAULT 'en',
    enabled        INTEGER NOT NULL DEFAULT 1,
    update_offset  INTEGER NOT NULL DEFAULT 0,
    created_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tg_drafts (                    -- customer message + drafted reply waiting for the owner's tap
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    business_id      INTEGER NOT NULL REFERENCES businesses(id),
    customer_chat_id INTEGER NOT NULL,
    customer_name    TEXT NOT NULL DEFAULT '',
    text             TEXT NOT NULL,
    reply            TEXT NOT NULL,
    status           TEXT NOT NULL DEFAULT 'pending',   -- pending | sent | skipped
    owner_msg_id     INTEGER,
    created_at       TEXT NOT NULL,
    decided_at       TEXT
);

CREATE TABLE IF NOT EXISTS pay_transactions (             -- Payme / Click transactions for an invoice (amounts in tiyin)
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    provider     TEXT NOT NULL,                         -- payme | click
    ext_id       TEXT NOT NULL,                         -- provider's transaction id
    invoice_id   INTEGER NOT NULL REFERENCES invoices(id),
    amount       INTEGER NOT NULL,                      -- tiyin (1 so'm = 100 tiyin)
    state        INTEGER NOT NULL DEFAULT 1,            -- 1 created, 2 paid, -1 cancelled, -2 cancelled after paid
    reason       INTEGER,
    provider_time INTEGER NOT NULL DEFAULT 0,           -- ms, as sent by the provider
    create_time  INTEGER NOT NULL,                      -- ms
    perform_time INTEGER NOT NULL DEFAULT 0,
    cancel_time  INTEGER NOT NULL DEFAULT 0,
    UNIQUE (provider, ext_id)
);

CREATE TABLE IF NOT EXISTS xray_reports (                 -- Money X-Ray: customers/money lost to slow or missing replies
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    business_id    INTEGER NOT NULL REFERENCES businesses(id),
    created_at     TEXT NOT NULL,
    lost_customers REAL NOT NULL DEFAULT 0,
    lost_money     REAL NOT NULL DEFAULT 0,
    currency       TEXT NOT NULL DEFAULT 'USD',
    data           TEXT NOT NULL                   -- JSON report
);

CREATE TABLE IF NOT EXISTS network_referrals (            -- Axon Network: one business's customer needs what another sells
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    from_business INTEGER NOT NULL REFERENCES businesses(id),   -- where the customer wrote
    to_business   INTEGER NOT NULL REFERENCES businesses(id),   -- who sells what the customer needs
    need          TEXT NOT NULL,                   -- the matched offer keyword
    excerpt       TEXT NOT NULL DEFAULT '',        -- what the customer wrote (no contact details)
    source_key    TEXT NOT NULL,                   -- message identity, so a message is suggested only once
    commission_pct REAL NOT NULL DEFAULT 0,
    approval_id   INTEGER REFERENCES approvals(id),
    status        TEXT NOT NULL DEFAULT 'suggested',   -- suggested | converted | lost
    sale_amount   REAL NOT NULL DEFAULT 0,
    commission    REAL NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL,
    closed_at     TEXT,
    UNIQUE (from_business, to_business, source_key)
);

CREATE TABLE IF NOT EXISTS action_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          TEXT NOT NULL,
    actor       TEXT NOT NULL,                     -- factory | agent slug | user
    action      TEXT NOT NULL,
    detail      TEXT NOT NULL DEFAULT '{}'         -- JSON
);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(path: Path | None = None) -> sqlite3.Connection:
    path = path or get_settings().database_path
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    """Add columns introduced after a database was first created (safe to run every time)."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(businesses)")}
    if "client_id" not in cols:
        conn.execute("ALTER TABLE businesses ADD COLUMN client_id INTEGER REFERENCES clients(id)")
        conn.commit()


def log_action(conn: sqlite3.Connection, actor: str, action: str, detail: dict[str, Any] | None = None) -> int:
    cur = conn.execute(
        "INSERT INTO action_log (ts, actor, action, detail) VALUES (?, ?, ?, ?)",
        (now(), actor, action, json.dumps(detail or {}, ensure_ascii=False)),
    )
    conn.commit()
    return cur.lastrowid


def create_business(conn: sqlite3.Connection, slug: str, name: str, description: str = "", goals: str = "") -> int:
    cur = conn.execute(
        "INSERT INTO businesses (slug, name, description, goals, created_at) VALUES (?, ?, ?, ?, ?)",
        (slug, name, description, goals, now()),
    )
    conn.commit()
    log_action(conn, "factory", "business_created", {"slug": slug})
    return cur.lastrowid


def create_agent(conn: sqlite3.Connection, business_id: int, slug: str, name: str, role: str = "", config_path: str = "") -> int:
    cur = conn.execute(
        "INSERT INTO agents (business_id, slug, name, role, config_path, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (business_id, slug, name, role, config_path, now()),
    )
    conn.commit()
    log_action(conn, "factory", "agent_created", {"business_id": business_id, "slug": slug})
    return cur.lastrowid


def request_approval(conn: sqlite3.Connection, kind: str, payload: dict[str, Any], run_id: int | None = None) -> int:
    """Queue an outbound action. Nothing is sent until a human approves it."""
    cur = conn.execute(
        "INSERT INTO approvals (run_id, kind, payload, created_at) VALUES (?, ?, ?, ?)",
        (run_id, kind, json.dumps(payload, ensure_ascii=False), now()),
    )
    conn.commit()
    log_action(conn, "safety", "approval_requested", {"approval_id": cur.lastrowid, "kind": kind})
    return cur.lastrowid


def supersede_approvals(conn: sqlite3.Connection, run_id: int, reason: str) -> int:
    """Retire still-pending drafts from a run that was redone (not a human approve/reject decision)."""
    cur = conn.execute("UPDATE approvals SET status = 'superseded', decided_at = ? WHERE run_id = ? AND status = 'pending'",
                       (now(), run_id))
    conn.commit()
    log_action(conn, "factory", "approvals_superseded", {"run_id": run_id, "count": cur.rowcount, "reason": reason})
    return cur.rowcount


def decide_approval(conn: sqlite3.Connection, approval_id: int, approved: bool) -> None:
    status = "approved" if approved else "rejected"
    conn.execute(
        "UPDATE approvals SET status = ?, decided_at = ? WHERE id = ? AND status = 'pending'",
        (status, now(), approval_id),
    )
    conn.commit()
    log_action(conn, "user", f"approval_{status}", {"approval_id": approval_id})
