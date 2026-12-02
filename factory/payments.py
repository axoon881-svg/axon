"""Payme and Click: clients pay invoices in so'm.

Keys live only in the environment (.env), the owner puts them there himself:
    PAYME_MERCHANT_ID, PAYME_KEY, PAYME_TEST=1 (test checkout, default)
    CLICK_SERVICE_ID, CLICK_MERCHANT_ID, CLICK_SECRET_KEY
    UZUM_SERVICE_ID, UZUM_LOGIN, UZUM_PASSWORD
    KASPI_ENABLED=1, KASPI_ALLOWED_IPS (default 194.187.247.152), KASPI_TRUST_PROXY=1 behind nginx
A provider without keys is simply not offered. Nothing here stores card numbers: the client pays on
the provider's own page, the provider calls us back, and only then the invoice becomes paid.

Payme: Merchant API (JSON-RPC, POST /pay/payme, Basic auth "Paycom:<key>").
Click: SHOP API (POST /pay/click/prepare and /pay/click/complete, md5 sign_string).
Uzum Bank: Merchant API (POST /pay/uzum/{check,create,confirm,reverse,status}, Basic auth, tiyin).
Kaspi: check/pay protocol (GET /pay/kaspi?command=..., tenge, only from Kaspi's IP).
Uzum and Kaspi have no pay link: the client opens the bank app, finds Axon and types the invoice number.
Uzum and Kaspi field names come from public integrations, not the banks' own PDFs: check them against
the spec the bank sends when you sign the contract.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import sqlite3
import time
from typing import Any
from urllib.parse import urlencode

import yaml

from . import billing, db
from .config import PROJECT_ROOT

PAYME_TIMEOUT_MS = 12 * 3600 * 1000  # Payme cancels an unpaid transaction after 12 hours


def _ms() -> int:
    return int(time.time() * 1000)


def _env(name: str) -> str:
    return os.getenv(name, "").strip()


def payme_ready() -> bool:
    return bool(_env("PAYME_MERCHANT_ID") and _env("PAYME_KEY"))


def click_ready() -> bool:
    return bool(_env("CLICK_SERVICE_ID") and _env("CLICK_MERCHANT_ID") and _env("CLICK_SECRET_KEY"))


def uzum_ready() -> bool:
    return bool(_env("UZUM_SERVICE_ID") and _env("UZUM_LOGIN") and _env("UZUM_PASSWORD"))


def kaspi_ready() -> bool:
    return _env("KASPI_ENABLED") == "1"


def providers() -> list[str]:
    """Click/Payme: a button to their page. Uzum/Kaspi: the client pays in the bank app by invoice number."""
    return [p for p, ok in (("click", click_ready()), ("payme", payme_ready()), ("uzum", uzum_ready()),
                            ("kaspi", kaspi_ready())) if ok]


# ---------------------------------------------------------------- amounts

def _local_prices(currency: str) -> dict[str, int]:
    data = yaml.safe_load((PROJECT_ROOT / "site" / "content.yaml").read_text(encoding="utf-8"))
    return data["prices"][currency]


def invoice_local(conn: sqlite3.Connection, invoice_id: int, currency: str) -> int | None:
    """Local price (UZS or KZT, whole units) of an invoice, from its plan. None if it has no local price."""
    row = conn.execute("""SELECT s.plan FROM invoices i JOIN subscriptions s ON s.id = i.subscription_id
                          WHERE i.id = ?""", (invoice_id,)).fetchone()
    if row is None:
        return None
    return _local_prices(currency).get(row["plan"])


def invoice_uzs(conn: sqlite3.Connection, invoice_id: int) -> int | None:
    return invoice_local(conn, invoice_id, "UZS")


def _invoice(conn: sqlite3.Connection, invoice_id: Any) -> sqlite3.Row | None:
    try:
        iid = int(invoice_id)
    except (TypeError, ValueError):
        return None
    return conn.execute("SELECT * FROM invoices WHERE id = ?", (iid,)).fetchone()


def _mark_paid(conn: sqlite3.Connection, invoice_id: int, provider: str, ext_id: str) -> None:
    inv = _invoice(conn, invoice_id)
    if inv is not None and inv["status"] == "unpaid":
        billing.record_payment(conn, invoice_id, provider, reference=f"{provider} {ext_id}", recorded_by=provider)


# ---------------------------------------------------------------- pay links

def payme_url(invoice_id: int, uzs: int, return_url: str = "") -> str:
    params = f"m={_env('PAYME_MERCHANT_ID')};ac.order_id={invoice_id};a={uzs * 100}"
    if return_url:
        params += f";c={return_url}"
    host = "https://checkout.test.paycom.uz" if _env("PAYME_TEST") != "0" else "https://checkout.paycom.uz"
    return f"{host}/{base64.b64encode(params.encode()).decode()}"


def click_url(invoice_id: int, uzs: int, return_url: str = "") -> str:
    q = {"service_id": _env("CLICK_SERVICE_ID"), "merchant_id": _env("CLICK_MERCHANT_ID"),
         "amount": f"{uzs:.2f}", "transaction_param": str(invoice_id)}
    if return_url:
        q["return_url"] = return_url
    return "https://my.click.uz/services/pay?" + urlencode(q)


# ---------------------------------------------------------------- Payme Merchant API

class PaymeError(Exception):
    def __init__(self, code: int, message: str, data: str | None = None):
        super().__init__(message)
        self.code, self.message, self.data = code, message, data


def payme_auth_ok(header: str | None) -> bool:
    key = _env("PAYME_KEY")
    if not key or not header or not header.startswith("Basic "):
        return False
    try:
        login, _, pwd = base64.b64decode(header[6:]).decode().partition(":")
    except Exception:
        return False
    return login == "Paycom" and hmac.compare_digest(pwd, key)


def _payme_check_order(conn: sqlite3.Connection, params: dict) -> sqlite3.Row:
    inv = _invoice(conn, (params.get("account") or {}).get("order_id"))
    if inv is None:
        raise PaymeError(-31050, "Invoice not found", "order_id")
    if inv["status"] != "unpaid":
        raise PaymeError(-31051, "Invoice is not waiting for payment", "order_id")
    uzs = invoice_uzs(conn, inv["id"])
    if uzs is None or params.get("amount") != uzs * 100:
        raise PaymeError(-31001, "Wrong amount")
    return inv


def _tx_result(tx: sqlite3.Row) -> dict:
    return {"create_time": tx["create_time"], "perform_time": tx["perform_time"], "cancel_time": tx["cancel_time"],
            "transaction": str(tx["id"]), "state": tx["state"], "reason": tx["reason"]}


def _payme_tx(conn: sqlite3.Connection, params: dict) -> sqlite3.Row:
    tx = conn.execute("SELECT * FROM pay_transactions WHERE provider = 'payme' AND ext_id = ?",
                      (str(params.get("id", "")),)).fetchone()
    if tx is None:
        raise PaymeError(-31003, "Transaction not found")
    return tx


def payme_handle(conn: sqlite3.Connection, method: str, params: dict) -> dict:
    params = params or {}
    if method == "CheckPerformTransaction":
        _payme_check_order(conn, params)
        return {"allow": True}

    if method == "CreateTransaction":
        ext = str(params.get("id", ""))
        tx = conn.execute("SELECT * FROM pay_transactions WHERE provider = 'payme' AND ext_id = ?", (ext,)).fetchone()
        if tx is not None:
            if tx["state"] != 1:
                raise PaymeError(-31008, "Transaction is not active")
            if _ms() - tx["create_time"] > PAYME_TIMEOUT_MS:
                conn.execute("UPDATE pay_transactions SET state = -1, reason = 4, cancel_time = ? WHERE id = ?",
                             (_ms(), tx["id"]))
                conn.commit()
                raise PaymeError(-31008, "Transaction timed out")
            return {"create_time": tx["create_time"], "transaction": str(tx["id"]), "state": 1}
        inv = _payme_check_order(conn, params)
        busy = conn.execute("""SELECT 1 FROM pay_transactions WHERE provider = 'payme' AND invoice_id = ? AND state = 1""",
                            (inv["id"],)).fetchone()
        if busy:
            raise PaymeError(-31050, "Another payment for this invoice is in progress", "order_id")
        now = _ms()
        cur = conn.execute("""INSERT INTO pay_transactions (provider, ext_id, invoice_id, amount, state, provider_time, create_time)
                              VALUES ('payme', ?, ?, ?, 1, ?, ?)""",
                           (ext, inv["id"], params["amount"], int(params.get("time") or 0), now))
        conn.commit()
        return {"create_time": now, "transaction": str(cur.lastrowid), "state": 1}

    if method == "PerformTransaction":
        tx = _payme_tx(conn, params)
        if tx["state"] == 2:
            return {"transaction": str(tx["id"]), "perform_time": tx["perform_time"], "state": 2}
        if tx["state"] != 1:
            raise PaymeError(-31008, "Transaction is cancelled")
        if _ms() - tx["create_time"] > PAYME_TIMEOUT_MS:
            conn.execute("UPDATE pay_transactions SET state = -1, reason = 4, cancel_time = ? WHERE id = ?", (_ms(), tx["id"]))
            conn.commit()
            raise PaymeError(-31008, "Transaction timed out")
        now = _ms()
        conn.execute("UPDATE pay_transactions SET state = 2, perform_time = ? WHERE id = ?", (now, tx["id"]))
        conn.commit()
        _mark_paid(conn, tx["invoice_id"], "payme", tx["ext_id"])
        return {"transaction": str(tx["id"]), "perform_time": now, "state": 2}

    if method == "CancelTransaction":
        tx = _payme_tx(conn, params)
        if tx["state"] in (-1, -2):
            return {"transaction": str(tx["id"]), "cancel_time": tx["cancel_time"], "state": tx["state"]}
        if tx["state"] == 2:  # money returned after the service was given: the owner must handle it by hand
            raise PaymeError(-31007, "Paid invoice cannot be cancelled automatically")
        now = _ms()
        conn.execute("UPDATE pay_transactions SET state = -1, reason = ?, cancel_time = ? WHERE id = ?",
                     (params.get("reason"), now, tx["id"]))
        conn.commit()
        return {"transaction": str(tx["id"]), "cancel_time": now, "state": -1}

    if method == "CheckTransaction":
        return _tx_result(_payme_tx(conn, params))

    if method == "GetStatement":
        rows = conn.execute("""SELECT * FROM pay_transactions WHERE provider = 'payme' AND provider_time BETWEEN ? AND ?
                               ORDER BY provider_time""", (int(params.get("from") or 0), int(params.get("to") or 0))).fetchall()
        return {"transactions": [{"id": r["ext_id"], "time": r["provider_time"], "amount": r["amount"],
                                  "account": {"order_id": str(r["invoice_id"])}, **_tx_result(r)} for r in rows]}

    raise PaymeError(-32601, "Method not found")


def payme_rpc(conn: sqlite3.Connection, body: dict, auth_header: str | None) -> dict:
    """One JSON-RPC request from Payme -> the JSON reply (always HTTP 200, errors inside)."""
    rid = body.get("id") if isinstance(body, dict) else None
    try:
        if not payme_auth_ok(auth_header):
            raise PaymeError(-32504, "Not authorized")
        if not isinstance(body, dict) or "method" not in body:
            raise PaymeError(-32600, "Bad request")
        result = payme_handle(conn, body["method"], body.get("params") or {})
        db.log_action(conn, "payme", body["method"], {"id": (body.get("params") or {}).get("id")})
        return {"jsonrpc": "2.0", "id": rid, "result": result}
    except PaymeError as e:
        err: dict[str, Any] = {"code": e.code, "message": {"ru": e.message, "uz": e.message, "en": e.message}}
        if e.data:
            err["data"] = e.data
        return {"jsonrpc": "2.0", "id": rid, "error": err}


# ---------------------------------------------------------------- Click SHOP API

def click_sign(f: dict, prepare_id: str = "") -> str:
    raw = (f"{f.get('click_trans_id', '')}{f.get('service_id', '')}{_env('CLICK_SECRET_KEY')}"
           f"{f.get('merchant_trans_id', '')}{prepare_id}{f.get('amount', '')}{f.get('action', '')}{f.get('sign_time', '')}")
    return hashlib.md5(raw.encode()).hexdigest()


def click_handle(conn: sqlite3.Connection, f: dict, stage: str) -> dict:
    """stage: prepare (action 0) or complete (action 1). f: the posted form fields."""
    out: dict[str, Any] = {"click_trans_id": f.get("click_trans_id"), "merchant_trans_id": f.get("merchant_trans_id")}

    def fail(code: int, note: str) -> dict:
        db.log_action(conn, "click", f"{stage}_error", {"code": code, "invoice": f.get("merchant_trans_id")})
        return {**out, "error": code, "error_note": note}

    if not click_ready():
        return fail(-8, "Click is not configured")
    prepare_id = f.get("merchant_prepare_id", "") if stage == "complete" else ""
    if not hmac.compare_digest(click_sign(f, prepare_id), str(f.get("sign_string", ""))):
        return fail(-1, "SIGN CHECK FAILED")
    if f.get("service_id") != _env("CLICK_SERVICE_ID"):
        return fail(-8, "Wrong service")
    if str(f.get("action")) != ("0" if stage == "prepare" else "1"):
        return fail(-3, "Action not found")
    inv = _invoice(conn, f.get("merchant_trans_id"))
    if inv is None:
        return fail(-5, "Invoice not found")
    uzs = invoice_uzs(conn, inv["id"])
    try:
        amount_ok = uzs is not None and round(float(f.get("amount", 0)), 2) == float(uzs)
    except ValueError:
        amount_ok = False
    if not amount_ok:
        return fail(-2, "Incorrect amount")
    ext = str(f.get("click_trans_id", ""))

    if stage == "prepare":
        if inv["status"] == "paid":
            return fail(-4, "Already paid")
        if inv["status"] != "unpaid":
            return fail(-9, "Invoice cancelled")
        tx = conn.execute("SELECT * FROM pay_transactions WHERE provider = 'click' AND ext_id = ?", (ext,)).fetchone()
        if tx is None:
            cur = conn.execute("""INSERT INTO pay_transactions (provider, ext_id, invoice_id, amount, state, create_time)
                                  VALUES ('click', ?, ?, ?, 1, ?)""", (ext, inv["id"], uzs * 100, _ms()))
            conn.commit()
            tx_id = cur.lastrowid
        else:
            tx_id = tx["id"]
        db.log_action(conn, "click", "prepare", {"invoice": inv["id"]})
        return {**out, "merchant_prepare_id": tx_id, "error": 0, "error_note": "Success"}

    tx = conn.execute("SELECT * FROM pay_transactions WHERE provider = 'click' AND ext_id = ? AND id = ?",
                      (ext, str(prepare_id))).fetchone()
    if tx is None:
        return fail(-6, "Transaction not found")
    if tx["state"] == 2:
        return fail(-4, "Already paid")
    if tx["state"] < 0:
        return fail(-9, "Transaction cancelled")
    if str(f.get("error", "0")) != "0":  # Click reports the payment failed on its side
        conn.execute("UPDATE pay_transactions SET state = -1, cancel_time = ? WHERE id = ?", (_ms(), tx["id"]))
        conn.commit()
        return fail(-9, "Transaction cancelled")
    conn.execute("UPDATE pay_transactions SET state = 2, perform_time = ? WHERE id = ?", (_ms(), tx["id"]))
    conn.commit()
    _mark_paid(conn, inv["id"], "click", ext)
    db.log_action(conn, "click", "complete", {"invoice": inv["id"]})
    return {**out, "merchant_confirm_id": tx["id"], "error": 0, "error_note": "Success"}


# ---------------------------------------------------------------- Uzum Bank Merchant API

UZUM_TIMEOUT_MS = 30 * 60 * 1000  # an unconfirmed Uzum transaction expires after 30 minutes
_UZUM_STATUS = {1: "CREATED", 2: "CONFIRMED", -1: "REVERSED", -2: "REVERSED"}


def uzum_auth_ok(header: str | None) -> bool:
    login, pwd = _env("UZUM_LOGIN"), _env("UZUM_PASSWORD")
    if not (login and pwd and header and header.startswith("Basic ")):
        return False
    try:
        got_login, _, got_pwd = base64.b64decode(header[6:]).decode().partition(":")
    except Exception:
        return False
    return hmac.compare_digest(got_login, login) and hmac.compare_digest(got_pwd, pwd)


def uzum_handle(conn: sqlite3.Connection, op: str, body: Any, auth_header: str | None) -> dict:
    """One Uzum callback (op: check | create | confirm | reverse | status) -> the JSON reply."""
    now = _ms()
    sid = body.get("serviceId") if isinstance(body, dict) else None

    def fail(code: int, note: str) -> dict:
        db.log_action(conn, "uzum", f"{op}_error", {"code": code})
        return {"serviceId": sid, "timestamp": now, "status": "FAILED", "errorCode": code, "errorNote": note}

    if not uzum_ready() or not uzum_auth_ok(auth_header):
        return fail(10001, "Access denied")
    if not isinstance(body, dict):
        return fail(10002, "JSON parse error")
    if str(sid) != _env("UZUM_SERVICE_ID"):
        return fail(10006, "Invalid serviceId")

    def order() -> sqlite3.Row | dict:
        acc = ((body.get("params") or {}).get("account") or {}).get("value")
        inv = _invoice(conn, acc)
        if inv is None:
            return fail(10007, "Invoice not found")
        if inv["status"] != "unpaid":
            return fail(10008, "Invoice already processed")
        return inv

    def tx_of() -> sqlite3.Row | None:
        return conn.execute("SELECT * FROM pay_transactions WHERE provider = 'uzum' AND ext_id = ?",
                            (str(body.get("transId", "")),)).fetchone()

    if op == "check":
        inv = order()
        if isinstance(inv, dict):
            return inv
        return {"serviceId": sid, "timestamp": now, "status": "OK", "data": {"account": {"value": str(inv["id"])}}}

    if op == "create":
        if not body.get("transId"):
            return fail(10005, "Missing transId")
        if tx_of() is not None:
            return fail(10010, "transId already exists")
        inv = order()
        if isinstance(inv, dict):
            return inv
        uzs = invoice_uzs(conn, inv["id"])
        if uzs is None or body.get("amount") != uzs * 100:
            return fail(10011, "Invalid amount")
        if conn.execute("""SELECT 1 FROM pay_transactions WHERE provider = 'uzum' AND invoice_id = ? AND state = 1
                           AND create_time > ?""", (inv["id"], now - UZUM_TIMEOUT_MS)).fetchone():
            return fail(10008, "Another payment for this invoice is in progress")
        conn.execute("""INSERT INTO pay_transactions (provider, ext_id, invoice_id, amount, state, provider_time, create_time)
                        VALUES ('uzum', ?, ?, ?, 1, ?, ?)""",
                     (str(body["transId"]), inv["id"], uzs * 100, int(body.get("timestamp") or 0), now))
        conn.commit()
        db.log_action(conn, "uzum", "create", {"invoice": inv["id"]})
        return {"serviceId": sid, "transId": body["transId"], "status": "CREATED", "transTime": now,
                "data": {"account": {"value": str(inv["id"])}}, "amount": uzs * 100}

    tx = tx_of()
    if tx is None:
        return fail(10014, "Transaction not found")
    base = {"serviceId": sid, "transId": tx["ext_id"], "data": {"account": {"value": str(tx["invoice_id"])}},
            "amount": tx["amount"]}

    if op == "confirm":
        if tx["state"] == 2:
            return fail(10016, "Already confirmed")
        if tx["state"] < 0:
            return fail(10015, "Transaction cancelled")
        if now - tx["create_time"] > UZUM_TIMEOUT_MS:
            conn.execute("UPDATE pay_transactions SET state = -1, reason = 4, cancel_time = ? WHERE id = ?", (now, tx["id"]))
            conn.commit()
            return fail(10015, "Transaction timed out")
        conn.execute("UPDATE pay_transactions SET state = 2, perform_time = ? WHERE id = ?", (now, tx["id"]))
        conn.commit()
        _mark_paid(conn, tx["invoice_id"], "uzum", tx["ext_id"])
        db.log_action(conn, "uzum", "confirm", {"invoice": tx["invoice_id"]})
        return {**base, "status": "CONFIRMED", "confirmTime": now}

    if op == "reverse":
        if tx["state"] < 0:
            return fail(10018, "Already reversed")
        if tx["state"] == 2:  # money for a paid invoice goes back only by hand, after the owner decides
            return fail(10017, "Paid invoice cannot be reversed automatically")
        conn.execute("UPDATE pay_transactions SET state = -1, cancel_time = ? WHERE id = ?", (now, tx["id"]))
        conn.commit()
        return {**base, "status": "REVERSED", "reverseTime": now}

    if op == "status":
        return {**base, "status": _UZUM_STATUS[tx["state"]], "transTime": tx["create_time"],
                "confirmTime": tx["perform_time"] or None, "reverseTime": tx["cancel_time"] or None}

    return fail(10003, "Invalid operation")


# ---------------------------------------------------------------- Kaspi check/pay

def kaspi_ip_ok(client_host: str | None, headers: Any) -> bool:
    """Kaspi signs nothing: only requests from Kaspi's own IP are accepted."""
    allowed = {ip.strip() for ip in (_env("KASPI_ALLOWED_IPS") or "194.187.247.152").split(",") if ip.strip()}
    host = headers.get("x-real-ip") if _env("KASPI_TRUST_PROXY") == "1" else client_host
    return bool(host) and host in allowed


def kaspi_handle(conn: sqlite3.Connection, q: dict) -> dict:
    """q: the query parameters Kaspi sent (command, txn_id, account, sum, txn_date). Amounts in tenge."""
    txn = str(q.get("txn_id", ""))
    out: dict[str, Any] = {"txn_id": txn}

    def res(code: int, comment: str, **kw: Any) -> dict:
        if code:
            db.log_action(conn, "kaspi", f"{q.get('command')}_error", {"result": code, "account": q.get("account")})
        return {**out, "result": code, "comment": comment, **kw}

    if not kaspi_ready():
        return res(5, "Приём оплат недоступен")
    if not (txn.isdigit() and len(txn) <= 18):
        return res(5, "Неверный txn_id")
    command = q.get("command")
    inv = _invoice(conn, q.get("account"))
    kzt = invoice_local(conn, inv["id"], "KZT") if inv is not None else None

    if command == "check":
        if inv is None or kzt is None:
            return res(1, "Счёт не найден")
        if inv["status"] != "unpaid":
            return res(5, "Счёт уже оплачен")
        return res(0, "", sum=float(kzt), fields={"field1": {"@name": "Счёт", "#text": inv["description"]}})

    if command == "pay":
        tx = conn.execute("SELECT * FROM pay_transactions WHERE provider = 'kaspi' AND ext_id = ?", (txn,)).fetchone()
        if tx is not None:  # Kaspi repeats a payment it already sent: answer the same, never pay twice
            return res(0, "OK", prv_txn_id=str(tx["id"]), sum=tx["amount"] / 100)
        if inv is None or kzt is None:
            return res(1, "Счёт не найден")
        if inv["status"] != "unpaid":
            return res(5, "Счёт уже оплачен")
        try:
            paid = round(float(q.get("sum", "")), 2)
        except ValueError:
            paid = -1.0
        if paid != float(kzt):
            return res(5, "Неверная сумма")
        now = _ms()
        cur = conn.execute("""INSERT INTO pay_transactions (provider, ext_id, invoice_id, amount, state, create_time, perform_time)
                              VALUES ('kaspi', ?, ?, ?, 2, ?, ?)""", (txn, inv["id"], kzt * 100, now, now))
        conn.commit()
        _mark_paid(conn, inv["id"], "kaspi", txn)
        db.log_action(conn, "kaspi", "pay", {"invoice": inv["id"]})
        return res(0, "OK", prv_txn_id=str(cur.lastrowid), sum=float(kzt))

    return res(5, "Неизвестная команда")
