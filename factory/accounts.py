"""Client accounts: password hashing (PBKDF2, standard library) and signed session cookies."""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import time
from pathlib import Path

from . import db
from .config import PROJECT_ROOT

PBKDF2_ROUNDS = 240_000
SESSION_DAYS = 14
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class AccountError(ValueError):
    """`code` is a key in site/i18n/<lang>.yaml -> errors, so the website can show it in the visitor's language."""

    def __init__(self, message: str, code: str = ""):
        super().__init__(message)
        self.code = code


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PBKDF2_ROUNDS)
    return f"pbkdf2${PBKDF2_ROUNDS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, rounds, salt, digest = stored.split("$")
        check = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(rounds))
        return hmac.compare_digest(check.hex(), digest)
    except (ValueError, TypeError):
        return False


def create_client(conn: sqlite3.Connection, name: str, email: str, company: str, password: str) -> int:
    name, email, company = name.strip(), email.strip().lower(), company.strip()
    if not name:
        raise AccountError("Please enter your name.", "name_required")
    if not EMAIL_RE.match(email):
        raise AccountError("Please enter a valid email address.", "email_invalid")
    if len(password) < 8:
        raise AccountError("The password must be at least 8 characters.", "password_short")
    if conn.execute("SELECT 1 FROM clients WHERE email = ?", (email,)).fetchone():
        raise AccountError("An account with this email already exists. Log in instead.", "email_exists")
    cur = conn.execute("INSERT INTO clients (name, email, company, password_hash, created_at) VALUES (?, ?, ?, ?, ?)",
                       (name, email, company, hash_password(password), db.now()))
    conn.commit()
    db.log_action(conn, "site", "client_signed_up", {"client_id": cur.lastrowid})
    return cur.lastrowid


def authenticate(conn: sqlite3.Connection, email: str, password: str) -> int | None:
    row = conn.execute("SELECT id, password_hash FROM clients WHERE email = ?", (email.strip().lower(),)).fetchone()
    if row and verify_password(password, row["password_hash"]):
        return row["id"]
    return None


# ---------- signed session cookie ----------

def _secret(path: Path | None = None) -> bytes:
    env = os.getenv("SITE_SECRET")
    if env:
        return env.encode()
    path = path or (PROJECT_ROOT / "data" / "site_secret.key")
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(secrets.token_hex(32))
    return path.read_text().strip().encode()


def make_session(client_id: int, secret: bytes | None = None, now: float | None = None) -> str:
    payload = f"{client_id}:{int((now or time.time()) + SESSION_DAYS * 86400)}"
    sig = hmac.new(secret or _secret(), payload.encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(payload.encode()).decode() + "." + base64.urlsafe_b64encode(sig).decode()


def read_session(token: str | None, secret: bytes | None = None, now: float | None = None) -> int | None:
    if not token or "." not in token:
        return None
    try:
        p64, _ = token.split(".", 1)
        payload = base64.urlsafe_b64decode(p64.encode())
        sig = hmac.new(secret or _secret(), payload, hashlib.sha256).digest()
        expected = base64.urlsafe_b64encode(payload).decode() + "." + base64.urlsafe_b64encode(sig).decode()
        if not hmac.compare_digest(expected.encode(), token.encode()):   # exact match: no padding tricks
            return None
        client_id, expires = payload.decode().split(":")
        if int(expires) < (now or time.time()):
            return None
        return int(client_id)
    except (ValueError, TypeError):
        return None
