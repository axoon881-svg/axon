"""Business knowledge ("the brain"): prices, FAQ, contacts and rules the owner gives once.

Every agent and the Telegram bot read it at run time, so answers use real prices instead of
"the manager will confirm". Facts not in the knowledge are still never invented.
"""
from __future__ import annotations

import csv
import io
import sqlite3
from typing import Any

from . import db

FIELDS = ("prices", "faq", "contacts", "rules")
MAX_FIELD = 8000          # characters per field
MAX_TOTAL = 12000         # characters handed to a model
HEADINGS = {"prices": "Products, services and prices", "faq": "Frequently asked questions",
            "contacts": "Address, hours and contacts", "rules": "Rules (delivery, payment, returns, tone)"}


def get(conn: sqlite3.Connection, business_id: int) -> dict[str, str]:
    row = conn.execute("SELECT * FROM business_knowledge WHERE business_id = ?", (business_id,)).fetchone()
    return {f: (row[f] if row else "") or "" for f in FIELDS} | {"updated_at": row["updated_at"] if row else ""}


def save(conn: sqlite3.Connection, business_id: int, data: dict[str, Any]) -> None:
    vals = {f: str(data.get(f) or "").strip()[:MAX_FIELD] for f in FIELDS}
    conn.execute("""INSERT INTO business_knowledge (business_id, prices, faq, contacts, rules, updated_at)
                    VALUES (:bid, :prices, :faq, :contacts, :rules, :ts)
                    ON CONFLICT(business_id) DO UPDATE SET prices = excluded.prices, faq = excluded.faq,
                      contacts = excluded.contacts, rules = excluded.rules, updated_at = excluded.updated_at""",
                 {"bid": business_id, "ts": db.now(), **vals})
    conn.commit()
    db.log_action(conn, "user", "knowledge_saved", {"business_id": business_id,
                                                   "chars": {f: len(v) for f, v in vals.items()}})


def text(conn: sqlite3.Connection, business_id: int | None = None, slug: str | None = None) -> str:
    """The knowledge as one Markdown block for a prompt ('' when the owner gave none)."""
    if business_id is None:
        row = conn.execute("SELECT id FROM businesses WHERE slug = ?", (slug,)).fetchone()
        if row is None:
            return ""
        business_id = row["id"]
    k = get(conn, business_id)
    parts = [f"## {HEADINGS[f]}\n{k[f]}" for f in FIELDS if k[f]]
    return "\n\n".join(parts)[:MAX_TOTAL]


def prompt_block(knowledge: str) -> str:
    if not knowledge:
        return ""
    return ("\n\nBUSINESS KNOWLEDGE from the owner (true facts: use prices, addresses, hours and rules exactly as "
            "written here; for anything not covered, never guess, say the manager will confirm):\n" + knowledge + "\n")


def extract_file(filename: str, data: bytes) -> str:
    """Plain text from an uploaded price list / FAQ: .txt .md .csv .xlsx. Raises ValueError for anything else."""
    name = filename.lower()
    if name.endswith((".txt", ".md")):
        return _decode(data)
    if name.endswith(".csv"):
        rows = csv.reader(io.StringIO(_decode(data)))
        return "\n".join(" | ".join(c.strip() for c in r if c.strip()) for r in rows if any(c.strip() for c in r))
    if name.endswith(".xlsx"):
        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        lines = []
        for ws in wb.worksheets:
            for r in ws.iter_rows(values_only=True):
                cells = [str(c).strip() for c in r if c is not None and str(c).strip()]
                if cells:
                    lines.append(" | ".join(cells))
        return "\n".join(lines)
    raise ValueError("unsupported")


def _decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "cp1251"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")
