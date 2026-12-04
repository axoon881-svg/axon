"""Payme (Merchant API) and Click (SHOP API). The visitor pays on the provider's own page; the provider
calls us back, and only an authenticated callback with the exact amount moves a listing.

Environment (your MChJ gets these when it signs the merchant contracts):
    PAYME_MERCHANT_ID, PAYME_KEY, PAYME_TEST=1 (test checkout until you set 0)
    CLICK_SERVICE_ID, CLICK_MERCHANT_ID, CLICK_SECRET_KEY
In the Payme cabinet set the account field name to `order_id`; endpoint: POST {SITE_URL}/pay/payme.
In the Click cabinet: Prepare URL {SITE_URL}/pay/click/prepare, Complete URL {SITE_URL}/pay/click/complete.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import sqlite3
import time
from typing import Any, Callable
from urllib.parse import urlencode

from . import board
from .config import env

PAYME_TIMEOUT_MS = 12 * 3600 * 1000  # Payme cancels an unpaid transaction after 12 hours
OnPaid = Callable[[board.Paid], None]


def _ms() -> int:
    return int(time.time() * 1000)


def payme_ready() -> bool:
    return bool(env("PAYME_MERCHANT_ID") and env("PAYME_KEY"))


def click_ready() -> bool:
    return bool(env("CLICK_SERVICE_ID") and env("CLICK_MERCHANT_ID") and env("CLICK_SECRET_KEY"))


def providers() -> list[str]:
    return [p for p, ok in (("click", click_ready()), ("payme", payme_ready())) if ok]


def _paid(conn: sqlite3.Connection, order_id: int, provider: str, on_paid: OnPaid | None) -> None:
    result = board.mark_paid(conn, order_id, provider)
    if result is not None and on_paid is not None:
        on_paid(result)


# ---------------------------------------------------------------- pay links

def payme_url(order: sqlite3.Row, return_url: str = "") -> str:
    params = f"m={env('PAYME_MERCHANT_ID')};ac.order_id={order['id']};a={order['amount'] * 100};l=uz"
    if return_url:
        params += f";c={return_url}"
    host = "https://checkout.test.paycom.uz" if env("PAYME_TEST", "1") != "0" else "https://checkout.paycom.uz"
    return f"{host}/{base64.b64encode(params.encode()).decode()}"


def click_url(order: sqlite3.Row, return_url: str = "") -> str:
    q = {"service_id": env("CLICK_SERVICE_ID"), "merchant_id": env("CLICK_MERCHANT_ID"),
         "amount": f"{order['amount']:.2f}", "transaction_param": str(order["id"])}
    if return_url:
        q["return_url"] = return_url
    return "https://my.click.uz/services/pay?" + urlencode(q)


# ---------------------------------------------------------------- Payme Merchant API

class PaymeError(Exception):
    def __init__(self, code: int, message: str, data: str | None = None):
        super().__init__(message)
        self.code, self.message, self.data = code, message, data


def payme_auth_ok(header: str | None) -> bool:
    key = env("PAYME_KEY")
    if not key or not header or not header.startswith("Basic "):
        return False
    try:
        login, _, pwd = base64.b64decode(header[6:]).decode().partition(":")
    except Exception:
        return False
    return login == "Paycom" and hmac.compare_digest(pwd, key)


def _payme_order(conn: sqlite3.Connection, params: dict) -> sqlite3.Row:
    order = board.order_by_id(conn, (params.get("account") or {}).get("order_id"))
    if order is None:
        raise PaymeError(-31050, "Buyurtma topilmadi", "order_id")
    if order["status"] != "pending":
        raise PaymeError(-31051, "Buyurtma to'lov kutmayapti", "order_id")
    if params.get("amount") != order["amount"] * 100:
        raise PaymeError(-31001, "Summa noto'g'ri")
    return order


def _tx_result(tx: sqlite3.Row) -> dict:
    return {"create_time": tx["create_time"], "perform_time": tx["perform_time"], "cancel_time": tx["cancel_time"],
            "transaction": str(tx["id"]), "state": tx["state"], "reason": tx["reason"]}


def _payme_tx(conn: sqlite3.Connection, params: dict) -> sqlite3.Row:
    tx = conn.execute("SELECT * FROM pay_transactions WHERE provider = 'payme' AND ext_id = ?",
                      (str(params.get("id", "")),)).fetchone()
    if tx is None:
        raise PaymeError(-31003, "Tranzaksiya topilmadi")
    return tx


def _expire(conn: sqlite3.Connection, tx: sqlite3.Row) -> None:
    conn.execute("UPDATE pay_transactions SET state = -1, reason = 4, cancel_time = ? WHERE id = ?", (_ms(), tx["id"]))
    board.cancel_order(conn, tx["order_id"])


def payme_handle(conn: sqlite3.Connection, method: str, params: dict, on_paid: OnPaid | None = None) -> dict:
    params = params or {}
    if method == "CheckPerformTransaction":
        _payme_order(conn, params)
        return {"allow": True}

    if method == "CreateTransaction":
        ext = str(params.get("id", ""))
        tx = conn.execute("SELECT * FROM pay_transactions WHERE provider = 'payme' AND ext_id = ?", (ext,)).fetchone()
        if tx is not None:
            if tx["state"] != 1:
                raise PaymeError(-31008, "Tranzaksiya faol emas")
            if _ms() - tx["create_time"] > PAYME_TIMEOUT_MS:
                _expire(conn, tx)
                raise PaymeError(-31008, "Tranzaksiya muddati o'tgan")
            return {"create_time": tx["create_time"], "transaction": str(tx["id"]), "state": 1}
        order = _payme_order(conn, params)
        if conn.execute("SELECT 1 FROM pay_transactions WHERE provider = 'payme' AND order_id = ? AND state = 1",
                        (order["id"],)).fetchone():
            raise PaymeError(-31050, "Bu buyurtma uchun boshqa to'lov jarayonda", "order_id")
        t = _ms()
        cur = conn.execute("""INSERT INTO pay_transactions (provider, ext_id, order_id, amount, state, provider_time, create_time)
                              VALUES ('payme', ?, ?, ?, 1, ?, ?)""",
                           (ext, order["id"], params["amount"], int(params.get("time") or 0), t))
        return {"create_time": t, "transaction": str(cur.lastrowid), "state": 1}

    if method == "PerformTransaction":
        tx = _payme_tx(conn, params)
        if tx["state"] == 2:
            return {"transaction": str(tx["id"]), "perform_time": tx["perform_time"], "state": 2}
        if tx["state"] != 1:
            raise PaymeError(-31008, "Tranzaksiya bekor qilingan")
        if _ms() - tx["create_time"] > PAYME_TIMEOUT_MS:
            _expire(conn, tx)
            raise PaymeError(-31008, "Tranzaksiya muddati o'tgan")
        t = _ms()
        conn.execute("UPDATE pay_transactions SET state = 2, perform_time = ? WHERE id = ?", (t, tx["id"]))
        _paid(conn, tx["order_id"], "payme", on_paid)
        return {"transaction": str(tx["id"]), "perform_time": t, "state": 2}

    if method == "CancelTransaction":
        tx = _payme_tx(conn, params)
        if tx["state"] in (-1, -2):
            return {"transaction": str(tx["id"]), "cancel_time": tx["cancel_time"], "state": tx["state"]}
        if tx["state"] == 2:  # the rank was already given: a refund is decided by hand
            raise PaymeError(-31007, "Bajarilgan to'lovni avtomatik bekor qilib bo'lmaydi")
        t = _ms()
        conn.execute("UPDATE pay_transactions SET state = -1, reason = ?, cancel_time = ? WHERE id = ?",
                     (params.get("reason"), t, tx["id"]))
        board.cancel_order(conn, tx["order_id"])
        return {"transaction": str(tx["id"]), "cancel_time": t, "state": -1}

    if method == "CheckTransaction":
        return _tx_result(_payme_tx(conn, params))

    if method == "GetStatement":
        rows = conn.execute("""SELECT * FROM pay_transactions WHERE provider = 'payme' AND provider_time BETWEEN ? AND ?
                               ORDER BY provider_time""", (int(params.get("from") or 0), int(params.get("to") or 0))).fetchall()
        return {"transactions": [{"id": r["ext_id"], "time": r["provider_time"], "amount": r["amount"],
                                  "account": {"order_id": str(r["order_id"])}, **_tx_result(r)} for r in rows]}

    raise PaymeError(-32601, "Method not found")


def payme_rpc(conn: sqlite3.Connection, body: Any, auth_header: str | None, on_paid: OnPaid | None = None) -> dict:
    """One JSON-RPC request from Payme -> the JSON reply (always HTTP 200, errors inside)."""
    rid = body.get("id") if isinstance(body, dict) else None
    try:
        if not payme_auth_ok(auth_header):
            raise PaymeError(-32504, "Ruxsat yo'q")
        if not isinstance(body, dict) or "method" not in body:
            raise PaymeError(-32600, "Noto'g'ri so'rov")
        return {"jsonrpc": "2.0", "id": rid, "result": payme_handle(conn, body["method"], body.get("params") or {}, on_paid)}
    except PaymeError as e:
        err: dict[str, Any] = {"code": e.code, "message": {"uz": e.message, "ru": e.message, "en": e.message}}
        if e.data:
            err["data"] = e.data
        return {"jsonrpc": "2.0", "id": rid, "error": err}


# ---------------------------------------------------------------- Click SHOP API

def click_sign(f: dict, prepare_id: str = "") -> str:
    raw = (f"{f.get('click_trans_id', '')}{f.get('service_id', '')}{env('CLICK_SECRET_KEY')}"
           f"{f.get('merchant_trans_id', '')}{prepare_id}{f.get('amount', '')}{f.get('action', '')}{f.get('sign_time', '')}")
    return hashlib.md5(raw.encode()).hexdigest()


def click_handle(conn: sqlite3.Connection, f: dict, stage: str, on_paid: OnPaid | None = None) -> dict:
    """stage: prepare (action 0) or complete (action 1). f: the posted form fields."""
    out: dict[str, Any] = {"click_trans_id": f.get("click_trans_id"), "merchant_trans_id": f.get("merchant_trans_id")}

    def fail(code: int, note: str) -> dict:
        return {**out, "error": code, "error_note": note}

    if not click_ready():
        return fail(-8, "Click is not configured")
    prepare_id = str(f.get("merchant_prepare_id", "")) if stage == "complete" else ""
    if not hmac.compare_digest(click_sign(f, prepare_id), str(f.get("sign_string", ""))):
        return fail(-1, "SIGN CHECK FAILED")
    if str(f.get("service_id")) != env("CLICK_SERVICE_ID"):
        return fail(-8, "Wrong service")
    if str(f.get("action")) != ("0" if stage == "prepare" else "1"):
        return fail(-3, "Action not found")
    order = board.order_by_id(conn, f.get("merchant_trans_id"))
    if order is None:
        return fail(-5, "Order not found")
    try:
        amount_ok = round(float(f.get("amount", 0)), 2) == float(order["amount"])
    except ValueError:
        amount_ok = False
    if not amount_ok:
        return fail(-2, "Incorrect amount")
    ext = str(f.get("click_trans_id", ""))

    if stage == "prepare":
        if order["status"] == "paid":
            return fail(-4, "Already paid")
        if order["status"] != "pending":
            return fail(-9, "Order cancelled")
        tx = conn.execute("SELECT * FROM pay_transactions WHERE provider = 'click' AND ext_id = ?", (ext,)).fetchone()
        if tx is None:
            cur = conn.execute("""INSERT INTO pay_transactions (provider, ext_id, order_id, amount, state, create_time)
                                  VALUES ('click', ?, ?, ?, 1, ?)""", (ext, order["id"], order["amount"] * 100, _ms()))
            tx_id = cur.lastrowid
        else:
            tx_id = tx["id"]
        return {**out, "merchant_prepare_id": tx_id, "error": 0, "error_note": "Success"}

    tx = conn.execute("SELECT * FROM pay_transactions WHERE provider = 'click' AND ext_id = ? AND id = ?",
                      (ext, prepare_id)).fetchone()
    if tx is None:
        return fail(-6, "Transaction not found")
    if tx["state"] == 2:
        return fail(-4, "Already paid")
    if tx["state"] < 0:
        return fail(-9, "Transaction cancelled")
    if str(f.get("error", "0")) != "0":  # Click says the payment failed on its side
        conn.execute("UPDATE pay_transactions SET state = -1, cancel_time = ? WHERE id = ?", (_ms(), tx["id"]))
        board.cancel_order(conn, order["id"])
        return fail(-9, "Transaction cancelled")
    conn.execute("UPDATE pay_transactions SET state = 2, perform_time = ? WHERE id = ?", (_ms(), tx["id"]))
    _paid(conn, order["id"], "click", on_paid)
    return {**out, "merchant_confirm_id": tx["id"], "error": 0, "error_note": "Success"}
