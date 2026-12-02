"""Client Telegram bots: a business connects its own bot (token from @BotFather).

Flow (human approval is kept):
  customer writes to the bot -> the AI Operator drafts a reply -> the owner gets it in Telegram with
  [✓ Send] [✗ Skip] buttons -> on Send the bot answers the customer. Nothing reaches a customer without a tap.

The owner links themselves once by opening t.me/<bot>?start=<link_code> (the code is shown in the portal).
Polling (getUpdates) runs in a background thread of the website; one loop serves every connected bot.
"""
from __future__ import annotations

import json
import secrets
import sqlite3
import threading
import time
from typing import Any, Callable

import httpx

from . import db, llm

API = "https://api.telegram.org/bot{token}/{method}"

T = {  # short bot texts, in the language the business uses on the site
    "linked": {"en": "Done! Reply drafts for your customers will come here.", "ru": "Готово! Сюда будут приходить черновики ответов вашим клиентам.",
               "kk": "Дайын! Клиенттерге жауап жобалары осында келеді.", "uz": "Tayyor! Mijozlaringizga javob qoralamalari shu yerga keladi."},
    "bad_code": {"en": "This link is not valid. Open the bot from your Axon portal.", "ru": "Ссылка недействительна. Откройте бота из кабинета Axon.",
                 "kk": "Сілтеме жарамсыз. Ботты Axon кабинетінен ашыңыз.", "uz": "Havola yaroqsiz. Botni Axon kabinetidan oching."},
    "draft": {"en": "Draft reply", "ru": "Черновик ответа", "kk": "Жауап жобасы", "uz": "Javob qoralamasi"},
    "send": {"en": "✓ Send", "ru": "✓ Отправить", "kk": "✓ Жіберу", "uz": "✓ Yuborish"},
    "skip": {"en": "✗ Skip", "ru": "✗ Пропустить", "kk": "✗ Өткізу", "uz": "✗ O‘tkazish"},
    "sent": {"en": "✓ Sent to the customer", "ru": "✓ Отправлено клиенту", "kk": "✓ Клиентке жіберілді", "uz": "✓ Mijozga yuborildi"},
    "skipped": {"en": "✗ Skipped", "ru": "✗ Пропущено", "kk": "✗ Өткізілді", "uz": "✗ O‘tkazildi"},
    "voice": {"en": "🎤 Voice message: it couldn't be recognised automatically. Please listen and answer yourself.",
              "ru": "🎤 Голосовое сообщение: распознать автоматически не удалось. Прослушайте и ответьте сами.",
              "kk": "🎤 Дауыстық хабар: автоматты түрде тану мүмкін болмады. Тыңдап, өзіңіз жауап беріңіз.",
              "uz": "🎤 Ovozli xabar: avtomatik tanib bo‘lmadi. Tinglab, o‘zingiz javob bering."},
    "voice_label": {"en": "voice", "ru": "голосовое", "kk": "дауыстық", "uz": "ovozli"},
    "owner_hint": {"en": "Owner? Send the code from your Axon portal here as a message.",
                   "ru": "Вы владелец? Отправьте сюда сообщением код из кабинета Axon.",
                   "kk": "Иесіз бе? Axon кабинетіндегі кодты осында хабар ретінде жіберіңіз.",
                   "uz": "Egasimisiz? Axon kabinetidagi kodni bu yerga xabar qilib yuboring."},
    "no_owner": {"en": "Thank you! We received your message and will reply soon.", "ru": "Спасибо! Мы получили ваше сообщение и скоро ответим.",
                 "kk": "Рахмет! Хабарыңызды алдық, жақында жауап береміз.", "uz": "Rahmat! Xabaringizni oldik, tez orada javob beramiz."},
}


class TelegramError(Exception):
    pass


def t(key: str, lang: str) -> str:
    return T[key].get(lang) or T[key]["en"]


def call(token: str, method: str, http: httpx.Client | None = None, **params: Any) -> Any:
    own = http is None
    http = http or httpx.Client(timeout=httpx.Timeout(40, connect=10))
    try:
        r = http.post(API.format(token=token, method=method), json=params)
        data = r.json()
    except (httpx.HTTPError, ValueError) as e:
        raise TelegramError(f"Telegram is not reachable: {e}") from e
    finally:
        if own:
            http.close()
    if not data.get("ok"):
        raise TelegramError(data.get("description", "Telegram error"))
    return data["result"]


# ---------------------------------------------------------------- connect / disconnect (portal)

def connect(conn: sqlite3.Connection, business_id: int, token: str, lang: str, http: httpx.Client | None = None) -> dict[str, Any]:
    """Check the token with getMe and store the bot. Returns {'username', 'link_code'}."""
    token = token.strip()
    if ":" not in token or len(token) < 30:
        raise TelegramError("bad_token")
    same = conn.execute("SELECT link_code, username FROM telegram_bots WHERE business_id = ? AND token = ?",
                        (business_id, token)).fetchone()
    if same:  # the same bot again (e.g. a double click): keep its code so links already opened stay valid
        return {"username": same["username"], "link_code": same["link_code"]}
    me = call(token, "getMe", http=http)
    try:
        call(token, "deleteWebhook", http=http)  # polling and webhooks can't both be on
    except TelegramError:
        pass
    code = secrets.token_urlsafe(8).replace("-", "").replace("_", "")[:10]
    conn.execute("""INSERT INTO telegram_bots (business_id, token, username, link_code, lang, enabled, created_at)
                    VALUES (?, ?, ?, ?, ?, 1, ?)
                    ON CONFLICT(business_id) DO UPDATE SET token = excluded.token, username = excluded.username,
                      link_code = excluded.link_code, lang = excluded.lang, enabled = 1, owner_chat_id = NULL,
                      update_offset = 0""",
                 (business_id, token, me.get("username", ""), code, lang, db.now()))
    conn.commit()
    db.log_action(conn, "user", "telegram_connected", {"business_id": business_id, "bot": me.get("username")})
    return {"username": me.get("username", ""), "link_code": code}


def disconnect(conn: sqlite3.Connection, business_id: int) -> None:
    conn.execute("DELETE FROM telegram_bots WHERE business_id = ?", (business_id,))
    conn.commit()
    db.log_action(conn, "user", "telegram_disconnected", {"business_id": business_id})


def bot_for(conn: sqlite3.Connection, business_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM telegram_bots WHERE business_id = ?", (business_id,)).fetchone()


# ---------------------------------------------------------------- drafting a reply

def draft_reply(business: sqlite3.Row, customer_text: str, lang: str, kn: str = "") -> str:
    from .knowledge import prompt_block
    from .workflows import tidy_reply
    system = (f"You are the customer support assistant of {business['name']}. About the business: "
              f"{business['description']}.{prompt_block(kn)}\nReply to the customer's message in the SAME language the "
              "customer used, short (1-4 sentences), warm and polite. Answer from the business knowledge when it covers "
              "the question. Never invent prices, addresses, phone numbers, opening hours or promises that are not in "
              "it; if you don't know, say the manager will confirm shortly. Plain text, no Markdown.")
    reply = llm.ask(customer_text, system=system, max_tokens=600).text.strip()
    return tidy_reply(reply, f"{business['description']}\n{kn}\n{customer_text}") or reply


# ---------------------------------------------------------------- handling one update

def download_file(token: str, file_id: str, http: httpx.Client | None = None) -> bytes:
    info = call(token, "getFile", http=http, file_id=file_id)
    own = http is None
    http = http or httpx.Client(timeout=httpx.Timeout(60, connect=10))
    try:
        r = http.get(f"https://api.telegram.org/file/bot{token}/{info['file_path']}")
        if r.status_code != 200:
            raise TelegramError(f"file download failed ({r.status_code})")
        return r.content
    except httpx.HTTPError as e:
        raise TelegramError(f"file download failed: {e}") from e
    finally:
        if own:
            http.close()


def _transcribe(audio: bytes, lang: str) -> tuple[str, str]:
    from . import speech
    return speech.transcribe(audio, lang)


def handle_update(conn: sqlite3.Connection, bot: sqlite3.Row, update: dict[str, Any],
                  http: httpx.Client | None = None, drafter: Callable[..., str] = draft_reply,
                  transcriber: Callable[[bytes, str], tuple[str, str]] = _transcribe) -> str:
    """Process one Telegram update for one bot. Returns a short label of what happened (for logs/tests)."""
    token, lang = bot["token"], bot["lang"] or "en"
    cb = update.get("callback_query")
    if cb:
        return _handle_button(conn, bot, cb, http)
    msg = update.get("message") or {}
    chat = msg.get("chat") or {}
    chat_id, text = chat.get("id"), (msg.get("text") or "").strip()
    if chat_id is None or chat.get("type", "private") != "private":
        return "ignored"
    if text == bot["link_code"]:               # the owner can also just send the code as a message
        text = f"/start {text}"
    if text.startswith("/start"):
        arg = text.split(maxsplit=1)[1].strip() if " " in text else ""
        if arg and arg == bot["link_code"]:
            conn.execute("UPDATE telegram_bots SET owner_chat_id = ? WHERE business_id = ?", (chat_id, bot["business_id"]))
            conn.commit()
            call(token, "sendMessage", http=http, chat_id=chat_id, text=t("linked", lang))
            return "owner_linked"
        if arg:
            call(token, "sendMessage", http=http, chat_id=chat_id, text=t("bad_code", lang))
            return "bad_code"
        if not bot["owner_chat_id"]:          # bare /start before the owner is linked: explain both paths
            call(token, "sendMessage", http=http, chat_id=chat_id, text=t("no_owner", lang) + "\n\n" + t("owner_hint", lang))
            return "start_hint"
        return "start"
    if bot["owner_chat_id"] and chat_id == bot["owner_chat_id"]:
        return "owner_message"          # the owner chatting with their own bot: nothing to do
    who = " ".join(x for x in (chat.get("first_name"), chat.get("last_name")) if x) or chat.get("username") or "?"
    voice = msg.get("voice") or msg.get("audio")
    heard = False
    if voice:
        if not bot["owner_chat_id"]:
            call(token, "sendMessage", http=http, chat_id=chat_id, text=t("no_owner", lang))
            return "no_owner"
        from .speech import MAX_SECONDS, SpeechError
        try:
            if int(voice.get("duration") or 0) > MAX_SECONDS:
                raise SpeechError("too long")
            text, _ = transcriber(download_file(token, voice["file_id"], http=http), lang)
            heard = True
        except Exception as e:  # any failure (not installed, too long, download, decoding): the owner gets the audio
            if not isinstance(e, (SpeechError, TelegramError)):
                e = SpeechError(f"{type(e).__name__}: {e}")
            call(token, "forwardMessage", http=http, chat_id=bot["owner_chat_id"], from_chat_id=chat_id,
                 message_id=msg.get("message_id"))
            call(token, "sendMessage", http=http, chat_id=bot["owner_chat_id"], text=f"{who}: {t('voice', lang)}")
            db.log_action(conn, "telegram", "voice_not_recognised", {"business_id": bot["business_id"], "why": str(e)[:120]})
            return "voice"
    if not text:
        return "ignored"
    if not bot["owner_chat_id"]:
        call(token, "sendMessage", http=http, chat_id=chat_id, text=t("no_owner", lang))
        return "no_owner"
    business = conn.execute("SELECT * FROM businesses WHERE id = ?", (bot["business_id"],)).fetchone()
    from . import knowledge
    kn = knowledge.text(conn, business_id=bot["business_id"])
    try:
        reply = drafter(business, text, lang, kn=kn) if drafter is draft_reply else drafter(business, text, lang)
    except llm.LLMError as e:
        call(token, "sendMessage", http=http, chat_id=bot["owner_chat_id"], text=f"💬 {who}: {text}\n\n⚠️ {e}")
        return "draft_failed"
    shown = f"🎤 ({t('voice_label', lang)}) «{text}»" if heard else text
    cur = conn.execute("""INSERT INTO tg_drafts (business_id, customer_chat_id, customer_name, text, reply, status, created_at)
                          VALUES (?, ?, ?, ?, ?, 'pending', ?)""",
                       (bot["business_id"], chat_id, who, shown, reply, db.now()))
    draft_id = cur.lastrowid
    conn.commit()
    keyboard = {"inline_keyboard": [[{"text": t("send", lang), "callback_data": f"send:{draft_id}"},
                                     {"text": t("skip", lang), "callback_data": f"skip:{draft_id}"}]]}
    sent = call(token, "sendMessage", http=http, chat_id=bot["owner_chat_id"],
                text=f"💬 {who}:\n{shown}\n\n✍️ {t('draft', lang)}:\n{reply}", reply_markup=keyboard)
    conn.execute("UPDATE tg_drafts SET owner_msg_id = ? WHERE id = ?", (sent.get("message_id"), draft_id))
    conn.commit()
    db.log_action(conn, "telegram", "draft_created", {"business_id": bot["business_id"], "draft_id": draft_id})
    return "draft_sent_to_owner"


def _handle_button(conn: sqlite3.Connection, bot: sqlite3.Row, cb: dict[str, Any], http: httpx.Client | None) -> str:
    token, lang = bot["token"], bot["lang"] or "en"
    from_id = (cb.get("from") or {}).get("id")
    action, _, raw_id = (cb.get("data") or "").partition(":")
    if from_id != bot["owner_chat_id"] or action not in ("send", "skip") or not raw_id.isdigit():
        call(token, "answerCallbackQuery", http=http, callback_query_id=cb.get("id"))
        return "button_ignored"
    d = conn.execute("SELECT * FROM tg_drafts WHERE id = ? AND business_id = ?", (int(raw_id), bot["business_id"])).fetchone()
    if d is None or d["status"] != "pending":
        call(token, "answerCallbackQuery", http=http, callback_query_id=cb.get("id"))
        return "already_done"
    if action == "send":
        call(token, "sendMessage", http=http, chat_id=d["customer_chat_id"], text=d["reply"])
    status = "sent" if action == "send" else "skipped"
    conn.execute("UPDATE tg_drafts SET status = ?, decided_at = ? WHERE id = ?", (status, db.now(), d["id"]))
    conn.commit()
    db.log_action(conn, "owner", f"telegram_reply_{status}", {"business_id": bot["business_id"], "draft_id": d["id"]})
    call(token, "answerCallbackQuery", http=http, callback_query_id=cb.get("id"), text=t(status, lang))
    msg = cb.get("message") or {}
    if msg.get("message_id"):
        try:
            call(token, "editMessageReplyMarkup", http=http, chat_id=bot["owner_chat_id"], message_id=msg["message_id"],
                 reply_markup={"inline_keyboard": [[{"text": t(status, lang), "callback_data": "done:0"}]]})
        except TelegramError:
            pass
    return status


# ---------------------------------------------------------------- polling

def poll_once(conn: sqlite3.Connection, bot: sqlite3.Row, http: httpx.Client | None = None, wait: int = 0) -> int:
    updates = call(bot["token"], "getUpdates", http=http, offset=bot["update_offset"] or 0, timeout=wait,
                   allowed_updates=["message", "callback_query"])
    for u in updates:
        try:
            outcome = handle_update(conn, bot, u, http=http)
            db.log_action(conn, "telegram", "update", {"business_id": bot["business_id"], "outcome": outcome})
        except TelegramError as e:
            db.log_action(conn, "telegram", "update_failed", {"business_id": bot["business_id"], "error": str(e)})
        conn.execute("UPDATE telegram_bots SET update_offset = ? WHERE business_id = ?", (u["update_id"] + 1, bot["business_id"]))
        conn.commit()
        bot = conn.execute("SELECT * FROM telegram_bots WHERE business_id = ?", (bot["business_id"],)).fetchone()
    return len(updates)


def run_forever(db_path, stop: threading.Event, interval: float = 2.0) -> None:
    """Background loop: serve every enabled bot, round-robin. Errors are logged, never crash the website."""
    with httpx.Client(timeout=httpx.Timeout(40, connect=10)) as http:
        while not stop.is_set():
            conn = db.connect(db_path)
            try:
                for bot in conn.execute("SELECT * FROM telegram_bots WHERE enabled = 1").fetchall():
                    try:
                        poll_once(conn, bot, http=http)
                    except TelegramError as e:
                        db.log_action(conn, "telegram", "poll_failed", {"business_id": bot["business_id"], "error": str(e)[:200]})
            finally:
                conn.close()
            stop.wait(interval)


def start_background(db_path) -> threading.Event:
    stop = threading.Event()
    threading.Thread(target=run_forever, args=(db_path, stop), name="telegram-bots", daemon=True).start()
    return stop
