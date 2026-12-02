"""Speech to text for voice messages (customers in Uzbekistan and Kazakhstan send a lot of voice).

Provider is chosen in .env:
  SPEECH_PROVIDER=local   (default) faster-whisper on this computer, free and private.
  SPEECH_PROVIDER=off     voice messages are forwarded to the owner as they are.
  SPEECH_MODEL=medium     any faster-whisper model name or a local folder with a converted model
                          (e.g. an Uzbek fine-tune converted to CTranslate2 for better Uzbek).
  SPEECH_MODEL_DIR=D:/axon-models   where models are downloaded (big files: keep them off a small C: drive).
Whisper understands Uzbek, Kazakh, Russian, Turkish and English. Karakalpak is not a Whisper language:
it is usually recognised as Uzbek or Kazakh, so quality is lower; the owner always sees the transcript.
"""
from __future__ import annotations

import io
import os
import threading
from pathlib import Path

LANG_HINT = {"uz": "uz", "kk": "kk", "ru": "ru", "en": None}   # site language -> Whisper language hint (None = detect)
MAX_SECONDS = 180

_model = None
_lock = threading.Lock()


class SpeechError(Exception):
    pass


def provider() -> str:
    return os.getenv("SPEECH_PROVIDER", "local").strip().lower()


def model_dir() -> Path:
    d = os.getenv("SPEECH_MODEL_DIR", "")
    if d:
        return Path(d)
    return Path("D:/axon-models") if Path("D:/").exists() else Path("data/models")


def _load():
    global _model
    with _lock:
        if _model is None:
            try:
                from faster_whisper import WhisperModel
            except ImportError as e:
                raise SpeechError("Speech recognition is not installed (pip install faster-whisper).") from e
            model_dir().mkdir(parents=True, exist_ok=True)
            # keep Hugging Face's own cache/temp files next to the model, not on a small C: drive
            os.environ.setdefault("HF_HOME", str(model_dir() / "hf"))
            os.environ.setdefault("HF_XET_CACHE", str(model_dir() / "hf" / "xet"))
            _model = WhisperModel(os.getenv("SPEECH_MODEL", "medium"), device="cpu", compute_type="int8",
                                  download_root=str(model_dir()))
    return _model


def transcribe(audio: bytes, lang: str | None = None) -> tuple[str, str]:
    """(text, detected language code). Raises SpeechError when off, not installed or nothing was heard."""
    if provider() == "off":
        raise SpeechError("Speech recognition is turned off (SPEECH_PROVIDER=off).")
    if provider() != "local":
        raise SpeechError(f"Unknown SPEECH_PROVIDER: {provider()}")
    model = _load()
    segments, info = model.transcribe(io.BytesIO(audio), language=LANG_HINT.get(lang or "", None),
                                      vad_filter=True, beam_size=5)
    text = " ".join(s.text.strip() for s in segments).strip()
    if not text:
        raise SpeechError("Nothing could be heard in this voice message.")
    return text, getattr(info, "language", lang or "")
