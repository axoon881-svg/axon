"""The board: who stands where, what it costs to pass them, and what happens when money arrives."""
from __future__ import annotations

import re
import secrets
import sqlite3
from dataclasses import dataclass
from urllib.parse import urlparse

from . import config, db


class BoardError(ValueError):
    """A message the visitor can read (in Uzbek)."""


# ---------------------------------------------------------------- reading the board

RANKED = """SELECT * FROM listings WHERE status = 'live' ORDER BY total DESC, first_paid_at ASC, id ASC"""


def ranked(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(RANKED).fetchall()


def rank_of(conn: sqlite3.Connection, listing_id: int) -> int | None:
    for i, row in enumerate(ranked(conn), start=1):
        if row["id"] == listing_id:
            return i
    return None


def round_up(amount: int) -> int:
    return -(-amount // config.STEP) * config.STEP


def price_to_reach(conn: sqlite3.Connection, rank: int, listing_id: int | None = None) -> int:
    """How much one more payment must be to stand at `rank` (1 = first).

    For a new listing (listing_id None) it is the whole first payment; for an existing one the top-up.
    Passing someone means having at least STEP more than they have: ties go to whoever paid first.
    """
    rows = [r for r in ranked(conn) if r["id"] != listing_id]
    own = 0
    if listing_id is not None:
        row = conn.execute("SELECT total FROM listings WHERE id = ?", (listing_id,)).fetchone()
        own = row["total"] if row else 0
    floor = config.MIN_TOPUP if listing_id is not None else config.MIN_FIRST
    if rank > len(rows):
        return floor
    need = rows[rank - 1]["total"] + config.STEP - own
    return max(floor, round_up(need))


def public(row: sqlite3.Row, rank: int) -> dict:
    return {"id": row["id"], "rank": rank, "title": row["title"], "tagline": row["tagline"],
            "category": row["category"], "category_name": config.CATEGORIES.get(row["category"], "Boshqa"),
            "host": host_of(row["url"]), "total": row["total"], "clicks": row["clicks"]}


def snapshot(conn: sqlite3.Connection) -> dict:
    rows = ranked(conn)
    listings = [public(r, i) for i, r in enumerate(rows, start=1)]
    feed = conn.execute("""SELECT e.amount, e.rank_after, e.rank_before, e.created_at, l.title FROM events e
                           JOIN listings l ON l.id = e.listing_id WHERE l.status = 'live'
                           ORDER BY e.id DESC LIMIT 12""").fetchall()
    return {
        "listings": listings,
        "to_first": price_to_reach(conn, 1),
        "stats": {"paid": db.counter(conn, "paid_total"), "listings": len(listings),
                  "visits": db.counter(conn, "visits")},
        "feed": [dict(r) for r in feed],
    }


# ---------------------------------------------------------------- checking what people submit

def host_of(url: str) -> str:
    h = urlparse(url).hostname or ""
    return h[4:] if h.startswith("www.") else h


def clean_url(raw: str) -> str:
    url = (raw or "").strip()
    if url.startswith("@"):  # a Telegram or Instagram handle typed on its own
        url = "https://t.me/" + url[1:]
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    p = urlparse(url)
    host = p.hostname or ""
    if p.scheme not in ("http", "https") or "." not in host or len(url) > 300 or " " in url:
        raise BoardError("Havola noto'g'ri. Masalan: https://t.me/kanalim yoki instagram.com/dokonim")
    if re.fullmatch(r"[\d.]+", host) or host in ("localhost",):
        raise BoardError("Havola sayt yoki sahifaga olib borishi kerak, IP manzil emas.")
    # strip tracking parameters, the board is not an ad network for someone else's referral links
    query = "&".join(q for q in p.query.split("&") if q and not q.lower().startswith(("utm_", "ref=", "fbclid", "gclid")))
    return p._replace(query=query, fragment="").geturl()


def check_text(*parts: str) -> None:
    joined = " ".join(parts).lower()
    for word in config.BLOCKED_WORDS:
        if word in joined:
            raise BoardError("Bunday mavzudagi ro'yxatlar qabul qilinmaydi. Qoidalarni o'qing.")


def clean_amount(raw: object, minimum: int) -> int:
    try:
        amount = int(str(raw).replace(" ", "").replace(" ", ""))
    except ValueError:
        raise BoardError("Summani raqam bilan yozing.") from None
    if amount < minimum:
        raise BoardError(f"Eng kam summa {fmt(minimum)} so'm.")
    if amount % config.STEP:
        raise BoardError(f"Summa {fmt(config.STEP)} so'mga karrali bo'lsin (masalan {fmt(round_up(amount))}).")
    if amount > config.MAX_AMOUNT:
        raise BoardError("Bunday katta summa uchun biz bilan bog'laning.")
    return amount


def fmt(n: int) -> str:
    return f"{n:,}".replace(",", " ")


# ---------------------------------------------------------------- orders

@dataclass
class NewListing:
    title: str
    url: str
    tagline: str
    category: str
    handle: str
    amount: int


def validate_new(data: dict) -> NewListing:
    title = (data.get("title") or "").strip()
    tagline = (data.get("tagline") or "").strip()
    category = (data.get("category") or "").strip()
    handle = (data.get("handle") or "").strip().lstrip("@")
    if not 2 <= len(title) <= 40:
        raise BoardError("Nom 2 dan 40 belgigacha bo'lsin.")
    if len(tagline) > 90:
        raise BoardError("Qisqa tavsif 90 belgidan oshmasin.")
    if category not in config.CATEGORIES:
        raise BoardError("Toifani tanlang.")
    if handle and not re.fullmatch(r"[A-Za-z0-9_.]{3,32}", handle):
        raise BoardError("Telegram yoki Instagram nomi faqat lotin harflari, raqam, _ va . dan iborat bo'lsin.")
    url = clean_url(data.get("url") or "")
    check_text(title, tagline, url, handle)
    return NewListing(title, url, tagline, category, handle, clean_amount(data.get("amount"), config.MIN_FIRST))


def _order(conn: sqlite3.Connection, listing_id: int, kind: str, amount: int) -> sqlite3.Row:
    token = secrets.token_urlsafe(9)
    cur = conn.execute("""INSERT INTO orders (token, listing_id, kind, amount, created_at) VALUES (?, ?, ?, ?, ?)""",
                       (token, listing_id, kind, amount, db.now()))
    return conn.execute("SELECT * FROM orders WHERE id = ?", (cur.lastrowid,)).fetchone()


def create_new(conn: sqlite3.Connection, data: dict) -> sqlite3.Row:
    item = validate_new(data)
    cur = conn.execute("""INSERT INTO listings (title, url, tagline, category, handle, created_at)
                          VALUES (?, ?, ?, ?, ?, ?)""",
                       (item.title, item.url, item.tagline, item.category, item.handle, db.now()))
    return _order(conn, cur.lastrowid, "new", item.amount)


def create_topup(conn: sqlite3.Connection, listing_id: object, amount: object) -> sqlite3.Row:
    try:
        lid = int(str(listing_id))
    except ValueError:
        raise BoardError("Ro'yxat topilmadi.") from None
    row = conn.execute("SELECT * FROM listings WHERE id = ? AND status = 'live'", (lid,)).fetchone()
    if row is None:
        raise BoardError("Ro'yxat topilmadi.")
    return _order(conn, lid, "topup", clean_amount(amount, config.MIN_TOPUP))


def order_by_id(conn: sqlite3.Connection, order_id: object) -> sqlite3.Row | None:
    try:
        oid = int(str(order_id))
    except ValueError:
        return None
    return conn.execute("SELECT * FROM orders WHERE id = ?", (oid,)).fetchone()


@dataclass
class Paid:
    listing_id: int
    title: str
    rank_before: int | None
    rank_after: int
    total: int
    took_first: bool
    first_before_title: str | None


def mark_paid(conn: sqlite3.Connection, order_id: int, provider: str) -> Paid | None:
    """Money arrived for an order: add it to the listing and move it up. Safe to call twice."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        order = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        if order is None or order["status"] != "pending":
            conn.execute("COMMIT")
            return None
        lid = order["listing_id"]
        before = ranked(conn)
        old_first = before[0] if before else None
        rank_before = next((i for i, r in enumerate(before, start=1) if r["id"] == lid), None)
        t = db.now()
        conn.execute("UPDATE orders SET status = 'paid', provider = ?, paid_at = ? WHERE id = ?", (provider, t, order_id))
        conn.execute("""UPDATE listings SET total = total + ?, last_paid_at = ?,
                        first_paid_at = COALESCE(first_paid_at, ?),
                        status = CASE WHEN status = 'draft' THEN 'live' ELSE status END WHERE id = ?""",
                     (order["amount"], t, t, lid))
        db.bump(conn, "paid_total", order["amount"])
        rank_after = rank_of(conn, lid) or 0
        conn.execute("INSERT INTO events (listing_id, amount, rank_before, rank_after, created_at) VALUES (?, ?, ?, ?, ?)",
                     (lid, order["amount"], rank_before, rank_after, t))
        listing = conn.execute("SELECT * FROM listings WHERE id = ?", (lid,)).fetchone()
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    took_first = rank_after == 1 and rank_before != 1
    return Paid(lid, listing["title"], rank_before, rank_after, listing["total"], took_first,
                old_first["title"] if old_first is not None and old_first["id"] != lid else None)


def cancel_order(conn: sqlite3.Connection, order_id: int) -> None:
    conn.execute("UPDATE orders SET status = 'cancelled' WHERE id = ? AND status = 'pending'", (order_id,))
