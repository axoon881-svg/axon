import json

import httpx
import pytest

from factory import envfile, telegram_setup as ts

TOKEN = "123456789:" + "A" * 35


def test_set_values_updates_and_adds(tmp_path):
    env = tmp_path / ".env"
    env.write_text("# comment\nANTHROPIC_API_KEY=old\nTELEGRAM_CHAT_ID=\n", encoding="utf-8")
    envfile.set_values({"ANTHROPIC_API_KEY": "sk-ant-new$1\\x", "TELEGRAM_CHAT_ID": "42", "NEW_KEY": "v"}, env)
    text = env.read_text(encoding="utf-8")
    assert "ANTHROPIC_API_KEY=sk-ant-new$1\\x\n" in text      # special characters kept literally
    assert "TELEGRAM_CHAT_ID=42" in text and "NEW_KEY=v" in text and "# comment" in text
    assert text.count("ANTHROPIC_API_KEY=") == 1
    with pytest.raises(ValueError):
        envfile.set_values({"X": "a\nEVIL=1"}, env)


def test_set_values_creates_from_example(tmp_path):
    (tmp_path / ".env.example").write_text("A=\nB=2\n", encoding="utf-8")
    envfile.set_values({"A": "1"}, tmp_path / ".env")
    assert (tmp_path / ".env").read_text(encoding="utf-8") == "A=1\nB=2\n"


def fake_telegram(updates_batches, status=200):
    sent = []

    def handler(req):
        method = req.url.path.rsplit("/", 1)[-1]
        body = json.loads(req.content or b"{}")
        sent.append((method, body))
        if status != 200:
            return httpx.Response(status, json={"ok": False, "description": "Unauthorized"})
        if method == "getMe":
            return httpx.Response(200, json={"ok": True, "result": {"username": "nexora_alerts_bot"}})
        if method == "getUpdates":
            return httpx.Response(200, json={"ok": True, "result": updates_batches.pop(0) if updates_batches else []})
        return httpx.Response(200, json={"ok": True, "result": {}})

    return httpx.Client(transport=httpx.MockTransport(handler)), sent


def test_check_token():
    client, _ = fake_telegram([])
    assert ts.check_token(client, TOKEN) == "nexora_alerts_bot"
    with pytest.raises(ts.SetupError, match="doesn't look like"):
        ts.check_token(client, "not-a-token")
    bad, _ = fake_telegram([], status=401)
    with pytest.raises(ts.SetupError, match="wrong"):
        ts.check_token(bad, TOKEN)


def test_waits_for_private_chat_and_skips_groups():
    batches = [
        [],
        [{"update_id": 5, "message": {"chat": {"id": -100, "type": "group"}}}],
        [{"update_id": 6, "message": {"chat": {"id": 777, "type": "private", "first_name": "Aqil"}}}],
    ]
    client, sent = fake_telegram(batches)
    assert ts.wait_for_private_chat(client, TOKEN) == (777, "Aqil")
    offsets = [b.get("offset") for m, b in sent if m == "getUpdates"]
    assert offsets == [None, None, 6]          # acknowledges seen updates


def test_wait_times_out():
    ticks = iter([0, 0, 200])
    client, _ = fake_telegram([])
    with pytest.raises(ts.SetupError, match="No message"):
        ts.wait_for_private_chat(client, TOKEN, timeout_s=120, clock=lambda: next(ticks))
