"""Axon Network: the businesses on this factory send each other customers.

A customer writes to a hotel: "do you know a taxi from the airport?". The hotel doesn't sell taxis,
but another business on the network does. The network notices it, drafts a short note for the
hotel's owner ("a customer needs a taxi; partner X offers it, X pays you 10% if they buy") and puts it
in Approvals. Nothing is sent automatically and the customer's contact details are never shared:
the owner asks the customer first, then introduces them.

A business joins by adding this to businesses/<slug>/business.yaml:

    network:
      join: true
      offers: [taxi, transfer, такси, taksi]   # words customers use for what you sell
      commission_pct: 10                       # what you pay the business that sent you a buyer
      contact: "@ravshan_taxi"                 # how partners reach you
"""
from __future__ import annotations

import hashlib
import re
import sqlite3
from pathlib import Path
from typing import Any

import yaml

from . import db, xray
from .config import BUSINESSES_DIR

# Phone numbers, e-mails, @usernames and links are removed before anything leaves the business.
_CONTACT = re.compile(r"(\+?\d[\d\s\-()]{6,}\d)|([\w.+-]+@[\w-]+\.[\w.]+)|(@\w{3,})|(https?://\S+)|(t\.me/\S+)")


def scrub(text: str) -> str:
    return _CONTACT.sub("[contact hidden]", re.sub(r"\s+", " ", text)).strip()


def profile(slug: str, base_dir: Path | None = None) -> dict[str, Any]:
    path = (base_dir or BUSINESSES_DIR) / slug / "business.yaml"
    raw = {}
    if path.is_file():
        raw = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("network") or {}
    offers = [str(o).strip().lower() for o in raw.get("offers") or [] if len(str(o).strip()) >= 3]
    return {"join": bool(raw.get("join")) and bool(offers), "offers": offers,
            "commission_pct": max(0.0, min(float(raw.get("commission_pct") or 0), 50.0)),
            "contact": str(raw.get("contact") or "")}


def members(conn: sqlite3.Connection, base_dir: Path | None = None) -> list[dict[str, Any]]:
    out = []
    for b in conn.execute("SELECT id, slug, name FROM businesses ORDER BY name"):
        p = profile(b["slug"], base_dir)
        if p["join"]:
            out.append({"id": b["id"], "slug": b["slug"], "name": b["name"], **p})
    return out


def match(text: str, partners: list[dict[str, Any]]) -> list[tuple[dict[str, Any], str]]:
    """Partners whose offer words appear (at a word start) in the customer's text."""
    low = " " + re.sub(r"\s+", " ", text.lower())
    out = []
    for p in partners:
        for word in p["offers"]:
            if re.search(r"[\s\W]" + re.escape(word), low):
                out.append((p, word))
                break
    return out


def scan(conn: sqlite3.Connection, slug: str, base_dir: Path | None = None) -> list[int]:
    """Look through this business's customer messages for needs other members sell.
    Each new match becomes a referral (status 'suggested') with a draft note in Approvals."""
    base = base_dir or BUSINESSES_DIR
    row = conn.execute("SELECT id, name FROM businesses WHERE slug = ?", (slug,)).fetchone()
    if row is None:
        raise ValueError(f"Business '{slug}' not found.")
    if not profile(slug, base)["join"]:
        raise ValueError("This business is not on the network yet. Add a 'network:' section with join: true "
                         "and your offers to its business.yaml.")
    partners = [m for m in members(conn, base) if m["slug"] != slug]
    created = []
    for msg in xray.collect(conn, slug, base):
        if msg.owner or not msg.text.strip():
            continue
        key = hashlib.sha1(f"{msg.thread}|{msg.ts.isoformat()}|{msg.text}".encode("utf-8")).hexdigest()[:16]
        for partner, word in match(msg.text, partners):
            excerpt = scrub(msg.text)[:300]
            cur = conn.execute(
                "INSERT OR IGNORE INTO network_referrals (from_business, to_business, need, excerpt, source_key, "
                "commission_pct, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (row["id"], partner["id"], word, excerpt, key, partner["commission_pct"], db.now()))
            if not cur.rowcount:
                continue                      # suggested before
            ref_id = cur.lastrowid
            body = (f"A customer of {row['name']} asked about \"{word}\":\n\"{excerpt}\"\n\n"
                    f"{partner['name']} offers this on the Axon Network"
                    + (f" and pays {partner['commission_pct']:g}% of the sale for a buyer you send" if partner["commission_pct"] else "")
                    + ".\n\nFirst ask the customer if they want the introduction. Then send them "
                    f"{partner['name']}'s contact{': ' + partner['contact'] if partner['contact'] else ''}.")
            appr = db.request_approval(conn, "referral", {
                "to": partner["name"], "subject": f"Referral: customer needs {word}", "body": body,
                "language": "", "context": f"Axon Network referral #{ref_id}", "agent": "axon-network"})
            conn.execute("UPDATE network_referrals SET approval_id = ? WHERE id = ?", (appr, ref_id))
            conn.commit()
            db.log_action(conn, "network", "referral_suggested",
                          {"referral_id": ref_id, "from": slug, "to": partner["slug"], "need": word})
            created.append(ref_id)
    conn.commit()
    return created


def close(conn: sqlite3.Connection, referral_id: int, sale_amount: float | None) -> None:
    """Record the outcome: a sale (commission = amount x partner's %) or lost (no sale)."""
    ref = conn.execute("SELECT * FROM network_referrals WHERE id = ?", (referral_id,)).fetchone()
    if ref is None:
        raise ValueError("Referral not found.")
    if ref["status"] != "suggested":
        raise ValueError("This referral is already closed.")
    if sale_amount is None:
        conn.execute("UPDATE network_referrals SET status = 'lost', closed_at = ? WHERE id = ?", (db.now(), referral_id))
    else:
        if sale_amount <= 0:
            raise ValueError("Enter the sale amount.")
        commission = round(sale_amount * ref["commission_pct"] / 100, 2)
        conn.execute("UPDATE network_referrals SET status = 'converted', sale_amount = ?, commission = ?, "
                     "closed_at = ? WHERE id = ?", (sale_amount, commission, db.now(), referral_id))
    conn.commit()
    db.log_action(conn, "user", "referral_closed", {"referral_id": referral_id, "sale_amount": sale_amount})


def referrals(conn: sqlite3.Connection, limit: int = 200) -> list[sqlite3.Row]:
    return conn.execute("""
        SELECT r.*, f.name AS from_name, t.name AS to_name, ap.status AS approval_status
        FROM network_referrals r
        JOIN businesses f ON f.id = r.from_business JOIN businesses t ON t.id = r.to_business
        LEFT JOIN approvals ap ON ap.id = r.approval_id
        ORDER BY r.id DESC LIMIT ?""", (limit,)).fetchall()


def balances(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Per business: customers sent and received, commission earned (sent buyers) and owed (received buyers)."""
    rows = conn.execute("""
        SELECT b.id, b.name,
          (SELECT COUNT(*) FROM network_referrals WHERE from_business = b.id) AS sent,
          (SELECT COUNT(*) FROM network_referrals WHERE to_business = b.id) AS received,
          (SELECT COALESCE(SUM(commission), 0) FROM network_referrals WHERE from_business = b.id) AS earned,
          (SELECT COALESCE(SUM(commission), 0) FROM network_referrals WHERE to_business = b.id) AS owes
        FROM businesses b""").fetchall()
    return [dict(r) for r in rows if r["sent"] or r["received"]]
