import pytest

from factory import speech


def test_off_and_unknown_provider(monkeypatch):
    monkeypatch.setenv("SPEECH_PROVIDER", "off")
    with pytest.raises(speech.SpeechError):
        speech.transcribe(b"x")
    monkeypatch.setenv("SPEECH_PROVIDER", "nope")
    with pytest.raises(speech.SpeechError):
        speech.transcribe(b"x")


def test_local_uses_language_hint_and_joins_segments(monkeypatch):
    class Seg:
        def __init__(self, t): self.text = t
    class Info:
        language = "uz"
    class FakeModel:
        def transcribe(self, audio, language=None, **kw):
            FakeModel.lang = language
            return iter([Seg(" Osh "), Seg("qancha?")]), Info()
    monkeypatch.setenv("SPEECH_PROVIDER", "local")
    monkeypatch.setattr(speech, "_load", lambda: FakeModel())
    assert speech.transcribe(b"audio", "uz") == ("Osh qancha?", "uz")
    assert FakeModel.lang == "uz"
    speech.transcribe(b"audio", "en")
    assert FakeModel.lang is None                          # English site: let Whisper detect the language


def test_silence_is_an_error(monkeypatch):
    class FakeModel:
        def transcribe(self, audio, **kw):
            return iter([]), type("I", (), {"language": "ru"})()
    monkeypatch.setenv("SPEECH_PROVIDER", "local")
    monkeypatch.setattr(speech, "_load", lambda: FakeModel())
    with pytest.raises(speech.SpeechError):
        speech.transcribe(b"audio", "ru")
