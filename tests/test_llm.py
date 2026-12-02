import os
from types import SimpleNamespace

import pytest

from factory import llm


class FakeClient:
    """Stands in for anthropic.Anthropic so these tests cost nothing."""

    def __init__(self, response):
        self._response = response
        self.sent = None
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.sent = kwargs
        return self._response


def _response(text="", stop_reason="end_turn"):
    return SimpleNamespace(
        content=[SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text=text)],
        model="claude-opus-5-5",
        stop_reason=stop_reason,
        stop_details=SimpleNamespace(explanation="test refusal"),
        usage=SimpleNamespace(input_tokens=10, output_tokens=5),
    )


def test_ask_claude_returns_text_and_sends_fallbacks():
    client = FakeClient(_response("Hello from Claude"))
    reply = llm.ask_claude("Hi", system="Be brief", client=client)
    assert reply.text == "Hello from Claude"
    assert client.sent["fallbacks"] == "default"
    assert client.sent["system"] == "Be brief"


def test_ask_claude_raises_on_refusal():
    with pytest.raises(llm.LLMError, match="declined"):
        llm.ask_claude("Hi", client=FakeClient(_response(stop_reason="refusal")))


def test_parse_json_handles_fences_and_prose():
    assert llm.parse_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert llm.parse_json('Here you go: [1, 2, 3] done') == [1, 2, 3]
    with pytest.raises(llm.LLMError):
        llm.parse_json("no json here")


def test_strip_thinking():
    assert llm.strip_thinking("<think>hmm</think>\n\npong") == "pong"
    assert llm.strip_thinking("We should say pong.\n</think>\n\npong") == "pong"   # opening tag missing
    assert llm.strip_thinking("plain") == "plain"


def test_provider_setting(monkeypatch):
    from factory.config import get_settings
    for value, expected in [("ollama", "ollama"), ("anthropic", "anthropic"), ("claude", "anthropic"), ("", "ollama")]:
        monkeypatch.setenv("PROVIDER", value)
        monkeypatch.delenv("LLM_PROVIDER", raising=False)
        assert get_settings().llm_provider == expected


def _ollama_up() -> bool:
    try:
        import httpx
        return httpx.get("http://localhost:11434/api/tags", timeout=2).status_code == 200
    except Exception:
        return False


@pytest.mark.skipif(not (os.getenv("ANTHROPIC_API_KEY") and os.getenv("PROVIDER", "ollama").lower() in ("anthropic", "claude")),
                    reason="live Claude test runs only with PROVIDER=anthropic and an API key (real, billed call)")
def test_live_claude_hello():
    reply = llm.ask("Reply with exactly the word: pong", effort="low", max_tokens=2000, provider="anthropic")
    assert "pong" in reply.text.lower()


@pytest.mark.skipif(not _ollama_up(), reason="Ollama is not running on localhost:11434")
def test_live_ollama_hello():
    reply = llm.ask("Reply with exactly the word: pong", provider="ollama")
    assert "pong" in reply.text.lower()
    assert "</think>" not in reply.text
