# Peshqadam

Kim ko'p to'lasa, o'sha birinchi turadi. An Uzbek pay-to-rank board in the spirit of outbid.lol:
shops, Telegram channels, bloggers and services pay in so'm through Click or Payme, and the board
is ordered by the total each listing has received.

![Desktop](screenshots/desk.png)

## Run locally

```bash
pip install fastapi uvicorn jinja2 httpx python-multipart
python -m peshqadam.demo data/demo.db          # optional: sample listings
PESHQADAM_DB=data/demo.db DEV_PAYMENTS=1 uvicorn peshqadam.app:create_app --factory --port 8800
```

Open http://localhost:8800. With `DEV_PAYMENTS=1` a "Test to'lov" button pays without money.
Admin panel: http://localhost:8800/admin, user `admin`, password from `ADMIN_PASSWORD`.

Tests: `python -m pytest peshqadam/tests -q`

## Rules (code: `board.py`, settings: `config.py`)

- First payment for a new listing: from 10 000 so'm. Later payments: from 5 000 so'm. Whole thousands only.
- Rank = sum of all payments. To pass someone you need at least 1 000 so'm more; ties go to whoever paid first.
- Anyone may top up any listing. No refunds once the rank is given.
- A listing appears only after a confirmed payment. Gambling, adult, drugs etc. are refused before payment
  (`BLOCKED_WORDS`); the admin can hide anything else afterwards.

## Payments (MChJ)

| Provider | What to set in its cabinet | Env |
|---|---|---|
| Payme Merchant API | Endpoint `POST {SITE_URL}/pay/payme`, account field `order_id` | `PAYME_MERCHANT_ID`, `PAYME_KEY`, `PAYME_TEST=0` for live |
| Click SHOP API | Prepare `{SITE_URL}/pay/click/prepare`, Complete `{SITE_URL}/pay/click/complete` | `CLICK_SERVICE_ID`, `CLICK_MERCHANT_ID`, `CLICK_SECRET_KEY` |

A provider without keys is simply not shown. Only an authenticated callback with the exact order amount
moves a listing; repeated callbacks never add money twice. Card data never touches this server.
Before going live, run the Payme sandbox test suite (test.paycom.uz) against the test key.

## The growth loop

Every time someone takes first place, the bot posts to the Telegram channel
(`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHANNEL_ID`): who is first, who fell to second, and what it costs to pass.
After paying, buyers get a "Telegram'da ulashish" button and copy text for Instagram stories.

## Deploy

Any small VPS: `uvicorn peshqadam.app:create_app --factory --host 127.0.0.1 --port 8800` behind nginx with HTTPS
(Payme and Click require HTTPS). The SQLite file in `PESHQADAM_DB` is the whole database: back it up daily.
