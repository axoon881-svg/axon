from __future__ import annotations

import sqlite3
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS listings (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    url TEXT NOT NULL,
    tagline TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL,
    handle TEXT NOT NULL DEFAULT '',
    total INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'draft',          -- draft (not paid yet) | live | hidden
    clicks INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL,
    first_paid_at INTEGER,
    last_paid_at INTEGER
);
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY,
    token TEXT NOT NULL UNIQUE,
    listing_id INTEGER NOT NULL REFERENCES listings(id),
    kind TEXT NOT NULL,                             -- new | topup
    amount INTEGER NOT NULL,                        -- so'm
    status TEXT NOT NULL DEFAULT 'pending',         -- pending | paid | cancelled
    provider TEXT,
    created_at INTEGER NOT NULL,
    paid_at INTEGER
);
CREATE TABLE IF NOT EXISTS pay_transactions (
    id INTEGER PRIMARY KEY,
    provider TEXT NOT NULL,
    ext_id TEXT NOT NULL,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    amount INTEGER NOT NULL,                        -- tiyin
    state INTEGER NOT NULL,                         -- 1 created, 2 done, -1/-2 cancelled
    reason INTEGER,
    provider_time INTEGER NOT NULL DEFAULT 0,
    create_time INTEGER NOT NULL,
    perform_time INTEGER NOT NULL DEFAULT 0,
    cancel_time INTEGER NOT NULL DEFAULT 0,
    UNIQUE (provider, ext_id)
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    listing_id INTEGER NOT NULL REFERENCES listings(id),
    amount INTEGER NOT NULL,
    rank_before INTEGER,
    rank_after INTEGER NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS counters (name TEXT PRIMARY KEY, value INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS listings_rank ON listings(status, total DESC, first_paid_at ASC);
"""


def now() -> int:
    return int(time.time())


def connect(path: Path | str) -> sqlite3.Connection:
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    return conn


def bump(conn: sqlite3.Connection, name: str, by: int = 1) -> None:
    conn.execute("INSERT INTO counters(name, value) VALUES (?, ?) ON CONFLICT(name) DO UPDATE SET value = value + ?",
                 (name, by, by))


def counter(conn: sqlite3.Connection, name: str) -> int:
    row = conn.execute("SELECT value FROM counters WHERE name = ?", (name,)).fetchone()
    return row["value"] if row else 0
