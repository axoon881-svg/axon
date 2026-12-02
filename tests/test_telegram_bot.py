import json

import httpx
import pytest

from factory import db, telegram_bot as tb

TOKEN = "7412345678:AAH" + "x" * 30
OWNER, CUSTOMER = 111, 222


class FakeTelegram:
    """Records every Bot API call and answers like Telegram would."""
    def __init__(self):
        self.calls, self.updates, self.next_id = [], [], 100

    def handler(self, request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        body = json.loads(request.content or b"{}")
        self.calls.append((method, body))
        if method == "getMe":
            return httpx.Response(200, json={"ok": True, "result": {"id": 1, "username": "axon_test_bot"}})
        if "/file/bot" in request.url.path:
            self.downloads = getattr(self, "downloads", 0) + 1
            return httpx.Response(200, content=b"OggS-fake-voice")
        if method == "getFile":
            return httpx.Response(200, json={"ok": True, "result": {"file_id": body["file_id"], "file_path": "voice/1.oga"}})
        if method == "getUpdates":
            ups = [u for u in self.updates if u["update_id"] >= body.get("offset", 0)]
            return httpx.Response(200, json={"ok": True, "result": ups})
        if method == "sendMessage":
            self.next_id += 1
            return httpx.Response(200, json={"ok": True, "result": {"message_id": self.next_id}})
        return httpx.Response(200, json={"ok": True, "result": True})

    def client(self):
        return httpx.Client(transport=httpx.MockTransport(self.handler))

    def sent(self, chat_id):
        return [b["text"] for m, b in self.calls if m == "sendMessage" and b["chat_id"] == chat_id]


@pytest.fixture
def setup(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    bid = db.create_business(conn, "plov-house", "Plov House", "A café in Nukus: plov, tea.")
    fake = FakeTelegram()
    return conn, bid, fake, fake.client()


def msg(update_id, chat_id, text=None, **extra):
    m = {"message_id": update_id, "chat": {"id": chat_id, "type": "private", "first_name": "Aziz"}, **extra}
    if text is not None:
        m["text"] = text
    return {"update_id": update_id, "message": m}


def test_polling_links_owner_and_moves_offset(setup):
    conn, bid, fake, http = setup
    info = tb.connect(conn, bid, TOKEN, "ru", http=http)
    assert info["username"] == "axon_test_bot"
    fake.updates = [msg(1, OWNER, f"/start {info['link_code']}")]
    assert tb.poll_once(conn, tb.bot_for(conn, bid), http=http) == 1
    assert tb.bot_for(conn, bid)["owner_chat_id"] == OWNER
    assert any("Готово" in t for t in fake.sent(OWNER))
    assert tb.bot_for(conn, bid)["update_offset"] == 2
    assert tb.poll_once(conn, tb.bot_for(conn, bid), http=http) == 0      # the same update is never handled twice


def test_customer_message_becomes_draft_and_send_button_delivers(setup):
    conn, bid, fake, http = setup
    info = tb.connect(conn, bid, TOKEN, "ru", http=http)
    tb.handle_update(conn, tb.bot_for(conn, bid), msg(1, OWNER, f"/start {info['link_code']}"), http=http)
    bot = tb.bot_for(conn, bid)
    out = tb.handle_update(conn, bot, msg(2, CUSTOMER, "Сколько стоит плов?"), http=http,
                           drafter=lambda b, text, lang: "Здравствуйте! Цену уточнит менеджер.")
    assert out == "draft_sent_to_owner"
    assert fake.sent(CUSTOMER) == []                         # nothing reaches the customer before the tap
    owner_msg = [b for m, b in fake.calls if m == "sendMessage" and b["chat_id"] == OWNER][-1]
    assert "Сколько стоит плов?" in owner_msg["text"] and "Цену уточнит менеджер" in owner_msg["text"]
    send_btn = owner_msg["reply_markup"]["inline_keyboard"][0][0]
    assert send_btn["text"] == "✓ Отправить"
    press = {"update_id": 3, "callback_query": {"id": "cb1", "from": {"id": OWNER}, "data": send_btn["callback_data"],
                                                "message": {"message_id": 5}}}
    assert tb.handle_update(conn, bot, press, http=http) == "sent"
    assert fake.sent(CUSTOMER) == ["Здравствуйте! Цену уточнит менеджер."]
    assert conn.execute("SELECT status FROM tg_drafts").fetchone()[0] == "sent"
    assert tb.handle_update(conn, bot, press, http=http) == "already_done"   # a second tap does nothing
    assert len(fake.sent(CUSTOMER)) == 1


def test_skip_and_strangers_cannot_press_buttons(setup):
    conn, bid, fake, http = setup
    info = tb.connect(conn, bid, TOKEN, "en", http=http)
    tb.handle_update(conn, tb.bot_for(conn, bid), msg(1, OWNER, f"/start {info['link_code']}"), http=http)
    bot = tb.bot_for(conn, bid)
    tb.handle_update(conn, bot, msg(2, CUSTOMER, "hi"), http=http, drafter=lambda *a: "Hello!")
    stranger = {"update_id": 3, "callback_query": {"id": "x", "from": {"id": CUSTOMER}, "data": "send:1"}}
    assert tb.handle_update(conn, bot, stranger, http=http) == "button_ignored"
    owner_skip = {"update_id": 4, "callback_query": {"id": "y", "from": {"id": OWNER}, "data": "skip:1"}}
    assert tb.handle_update(conn, bot, owner_skip, http=http) == "skipped"
    assert fake.sent(CUSTOMER) == []


def test_before_owner_links_customer_gets_holding_reply_and_bad_code(setup):
    conn, bid, fake, http = setup
    tb.connect(conn, bid, TOKEN, "uz", http=http)
    bot = tb.bot_for(conn, bid)
    assert tb.handle_update(conn, bot, msg(1, CUSTOMER, "salom"), http=http) == "no_owner"
    assert "Rahmat" in fake.sent(CUSTOMER)[0]
    assert tb.handle_update(conn, bot, msg(2, CUSTOMER, "/start wrongcode"), http=http) == "bad_code"
    assert tb.bot_for(conn, bid)["owner_chat_id"] is None


def linked(setup, lang="uz"):
    conn, bid, fake, http = setup
    info = tb.connect(conn, bid, TOKEN, lang, http=http)
    tb.handle_update(conn, tb.bot_for(conn, bid), msg(1, OWNER, f"/start {info['link_code']}"), http=http)
    return tb.bot_for(conn, bid)


def test_voice_is_recognised_and_becomes_a_draft(setup):
    conn, bid, fake, http = setup
    bot = linked(setup, "uz")
    heard = {}
    def transcriber(audio, lang):
        heard.update(audio=audio, lang=lang)
        return "Osh qancha turadi?", "uz"
    out = tb.handle_update(conn, bot, msg(2, CUSTOMER, voice={"file_id": "v1", "duration": 4}), http=http,
                           transcriber=transcriber, drafter=lambda b, text, lang: f"Javob: {text}")
    assert out == "draft_sent_to_owner"
    assert heard == {"audio": b"OggS-fake-voice", "lang": "uz"}
    owner_text = fake.sent(OWNER)[-1]
    assert "🎤 (ovozli) «Osh qancha turadi?»" in owner_text and "Javob: Osh qancha turadi?" in owner_text
    assert fake.sent(CUSTOMER) == []                       # still waits for the owner's tap


def test_voice_falls_back_to_forward_when_not_recognised(setup):
    conn, bid, fake, http = setup
    bot = linked(setup, "kk")
    from factory.speech import SpeechError
    def broken(audio, lang):
        raise SpeechError("not installed")
    out = tb.handle_update(conn, bot, msg(2, CUSTOMER, voice={"file_id": "v1", "duration": 4}), http=http, transcriber=broken)
    assert out == "voice"
    assert ("forwardMessage", {"chat_id": OWNER, "from_chat_id": CUSTOMER, "message_id": 2}) in fake.calls
    assert "тану мүмкін болмады" in fake.sent(OWNER)[-1]


def test_long_voice_is_forwarded_without_downloading(setup):
    conn, bid, fake, http = setup
    bot = linked(setup)
    out = tb.handle_update(conn, bot, msg(2, CUSTOMER, voice={"file_id": "v1", "duration": 600}), http=http,
                           transcriber=lambda a, l: ("x", "uz"))
    assert out == "voice" and getattr(fake, "downloads", 0) == 0


def test_double_connect_keeps_the_link_code(setup):
    conn, bid, fake, http = setup
    first = tb.connect(conn, bid, TOKEN, "uz", http=http)
    second = tb.connect(conn, bid, TOKEN, "uz", http=http)          # double click on «Ulash»
    assert second["link_code"] == first["link_code"]
    out = tb.handle_update(conn, tb.bot_for(conn, bid), msg(1, OWNER, f"/start {first['link_code']}"), http=http)
    assert out == "owner_linked"


def test_owner_can_send_code_as_plain_message_and_bare_start_gets_hint(setup):
    conn, bid, fake, http = setup
    info = tb.connect(conn, bid, TOKEN, "ru", http=http)
    assert tb.handle_update(conn, tb.bot_for(conn, bid), msg(1, OWNER, "/start"), http=http) == "start_hint"
    assert "код из кабинета" in fake.sent(OWNER)[-1]
    assert tb.handle_update(conn, tb.bot_for(conn, bid), msg(2, OWNER, info["link_code"]), http=http) == "owner_linked"
    assert tb.bot_for(conn, bid)["owner_chat_id"] == OWNER


def test_bad_token_is_rejected_without_network(setup):
    conn, bid, fake, http = setup
    with pytest.raises(tb.TelegramError):
        tb.connect(conn, bid, "not-a-token", "en", http=http)
    assert fake.calls == []


def test_portal_connect_shows_start_link(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from factory import site_app, intake
    fake = FakeTelegram()
    real_call = tb.call
    monkeypatch.setattr(tb, "call", lambda token, method, http=None, **p: real_call(token, method, http=fake.client(), **p))
    client = TestClient(site_app.create_site(db_path=tmp_path / "t.db", files_root=tmp_path, run_in_thread=False,
                                             secret=b"k" * 32))
    client.post("/signup?lang=ru", data={"name": "A", "email": "a@example.com", "password": "longpassword", "plan": "trial"})
    client.post("/app/new/pack", data={"pack": "cafe", "name": "Plov House", "city": "Nukus"})
    page = client.post("/app/b/plov-house/telegram", data={"token": TOKEN}).text
    assert "@axon_test_bot" in page and "https://t.me/axon_test_bot?start=" in page
    bad = client.post("/app/b/plov-house/telegram/disconnect")
    assert "Подключить" in bad.text
