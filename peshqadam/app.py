"""Peshqadam web app: pages, JSON API, Payme/Click callbacks and the admin panel.

Run:  uvicorn peshqadam.app:create_app --factory --port 8800      (from the repository root)
"""
from __future__ import annotations

import hmac
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import board, config, db, notify, payments

_basic = HTTPBasic(realm="Peshqadam admin")


def create_app(db_path: Path | str | None = None) -> FastAPI:
    app = FastAPI(title="Peshqadam", docs_url=None, redoc_url=None, openapi_url=None)
    conn = db.connect(db_path or config.db_path())
    lock = threading.RLock()
    templates = Jinja2Templates(directory=str(config.ROOT / "templates"))
    templates.env.filters["som"] = board.fmt
    app.mount("/static", StaticFiles(directory=str(config.ROOT / "static")), name="static")
    app.state.conn = conn

    @contextmanager
    def database() -> Iterator[sqlite3.Connection]:
        with lock:
            yield conn

    def page(request: Request, name: str, **ctx: object) -> HTMLResponse:
        base = {"categories": config.CATEGORIES, "min_first": config.MIN_FIRST, "min_topup": config.MIN_TOPUP,
                "step": config.STEP, "site_url": config.site_url()}
        return templates.TemplateResponse(request, name, {**base, **ctx})

    def order_view(c: sqlite3.Connection, order: sqlite3.Row) -> dict:
        listing = c.execute("SELECT * FROM listings WHERE id = ?", (order["listing_id"],)).fetchone()
        rank = board.rank_of(c, listing["id"]) if listing["status"] == "live" else None
        options = payments.providers() + (["dev"] if config.dev_payments() else [])
        return {"token": order["token"], "status": order["status"], "kind": order["kind"], "amount": order["amount"],
                "title": listing["title"], "listing_id": listing["id"], "total": listing["total"], "rank": rank,
                "pay": [{"provider": p, "url": f"/pay/{order['token']}/{p}"} for p in options],
                "page": f"/buyurtma/{order['token']}"}

    # ------------------------------------------------------------ pages

    @app.get("/", response_class=HTMLResponse)
    def home(request: Request) -> HTMLResponse:
        with database() as c:
            if not request.cookies.get("pq_v"):
                db.bump(c, "visits")
            snap = board.snapshot(c)
        resp = page(request, "index.html", snap=snap, dev=config.dev_payments())
        resp.set_cookie("pq_v", "1", max_age=24 * 3600, httponly=True, samesite="lax")
        return resp

    @app.get("/qoidalar", response_class=HTMLResponse)
    def rules(request: Request) -> HTMLResponse:
        return page(request, "rules.html")

    @app.get("/buyurtma/{token}", response_class=HTMLResponse)
    def order_page(request: Request, token: str) -> HTMLResponse:
        with database() as c:
            order = c.execute("SELECT * FROM orders WHERE token = ?", (token,)).fetchone()
            if order is None:
                raise HTTPException(404)
            view = order_view(c, order)
        return page(request, "order.html", o=view)

    @app.get("/go/{listing_id}")
    def go(listing_id: int) -> RedirectResponse:
        with database() as c:
            row = c.execute("SELECT url FROM listings WHERE id = ? AND status = 'live'", (listing_id,)).fetchone()
            if row is None:
                raise HTTPException(404)
            c.execute("UPDATE listings SET clicks = clicks + 1 WHERE id = ?", (listing_id,))
        return RedirectResponse(row["url"], status_code=302)

    # ------------------------------------------------------------ JSON API

    @app.get("/api/board")
    def api_board() -> dict:
        with database() as c:
            return board.snapshot(c)

    @app.post("/api/orders")
    async def api_new(request: Request) -> JSONResponse:
        data = await request.json()
        with database() as c:
            try:
                if data.get("listing_id"):
                    order = board.create_topup(c, data["listing_id"], data.get("amount"))
                else:
                    order = board.create_new(c, data)
            except board.BoardError as e:
                return JSONResponse({"error": str(e)}, status_code=400)
            return JSONResponse(order_view(c, order))

    @app.get("/api/orders/{token}")
    def api_order(token: str) -> dict:
        with database() as c:
            order = c.execute("SELECT * FROM orders WHERE token = ?", (token,)).fetchone()
            if order is None:
                raise HTTPException(404)
            return order_view(c, order)

    # ------------------------------------------------------------ payments

    @app.get("/pay/{token}/{provider}")
    def pay(token: str, provider: str) -> RedirectResponse:
        with database() as c:
            order = c.execute("SELECT * FROM orders WHERE token = ?", (token,)).fetchone()
            if order is None:
                raise HTTPException(404)
            back = f"{config.site_url()}/buyurtma/{token}"
            if order["status"] != "pending":
                return RedirectResponse(back, status_code=303)
            if provider == "click" and payments.click_ready():
                return RedirectResponse(payments.click_url(order, back), status_code=303)
            if provider == "payme" and payments.payme_ready():
                return RedirectResponse(payments.payme_url(order, back), status_code=303)
            if provider == "dev" and config.dev_payments():
                payments._paid(c, order["id"], "dev", notify.on_paid)
                return RedirectResponse(f"/buyurtma/{token}", status_code=303)
        raise HTTPException(404)

    @app.post("/pay/payme")
    async def payme(request: Request) -> JSONResponse:
        try:
            body = await request.json()
        except Exception:
            body = None
        with database() as c:
            return JSONResponse(payments.payme_rpc(c, body, request.headers.get("authorization"), notify.on_paid))

    @app.post("/pay/click/{stage}")
    async def click(stage: str, request: Request) -> JSONResponse:
        if stage not in ("prepare", "complete"):
            raise HTTPException(404)
        form = dict(await request.form())
        with database() as c:
            return JSONResponse(payments.click_handle(c, form, stage, notify.on_paid))

    # ------------------------------------------------------------ admin

    def admin(creds: HTTPBasicCredentials = Depends(_basic)) -> None:
        pwd = config.env("ADMIN_PASSWORD")
        if not pwd or not (creds.username == "admin" and hmac.compare_digest(creds.password, pwd)):
            raise HTTPException(401, headers={"WWW-Authenticate": 'Basic realm="Peshqadam admin"'})

    @app.get("/admin", response_class=HTMLResponse, dependencies=[Depends(admin)])
    def admin_home(request: Request) -> HTMLResponse:
        with database() as c:
            listings = c.execute("""SELECT * FROM listings WHERE status != 'draft'
                                    ORDER BY status = 'hidden', total DESC""").fetchall()
            orders = c.execute("""SELECT o.*, l.title FROM orders o JOIN listings l ON l.id = o.listing_id
                                  ORDER BY o.id DESC LIMIT 60""").fetchall()
            stats = {"paid": db.counter(c, "paid_total"), "visits": db.counter(c, "visits"),
                     "pending": c.execute("SELECT COUNT(*) FROM orders WHERE status='pending'").fetchone()[0]}
        return page(request, "admin.html", listings=listings, orders=orders, stats=stats,
                    providers=payments.providers())

    @app.post("/admin/listings/{listing_id}", dependencies=[Depends(admin)])
    async def admin_edit(listing_id: int, request: Request) -> RedirectResponse:
        form = await request.form()
        with database() as c:
            action = form.get("action")
            if action in ("hide", "show"):
                c.execute("UPDATE listings SET status = ? WHERE id = ? AND status != 'draft'",
                          ("hidden" if action == "hide" else "live", listing_id))
            elif action == "edit":
                try:
                    url = board.clean_url(str(form.get("url", "")))
                except board.BoardError as e:
                    raise HTTPException(400, str(e)) from None
                c.execute("UPDATE listings SET title = ?, tagline = ?, url = ? WHERE id = ?",
                          (str(form.get("title", ""))[:40], str(form.get("tagline", ""))[:90],
                           url, listing_id))
        return RedirectResponse("/admin", status_code=303)

    @app.get("/robots.txt")
    def robots() -> Response:
        return Response("User-agent: *\nDisallow: /admin\nDisallow: /go/\nDisallow: /buyurtma/\n", media_type="text/plain")

    return app

