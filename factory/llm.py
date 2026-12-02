"""One small interface for the language model: Claude (default) or a local Ollama model.

Tool-using agent loops (web search, etc.) live in runner.py and talk to Claude directly;
this module covers plain "ask a question, get text/JSON back" calls used by the factory.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

import httpx

from .config import get_settings

# On a safety decline the API retries the same request on a suitable fallback model.
FALLBACK_BETA = "server-side-fallback-2026-07-01"


class LLMError(RuntimeError):
    pass


@dataclass
class LLMReply:
    text: str
    model: str
    stop_reason: str
    input_tokens: int = 0
    output_tokens: int = 0


def _claude_client():
    import anthropic

    settings = get_settings()
    if not settings.anthropic_api_key:
        raise LLMError("ANTHROPIC_API_KEY is empty. Put your key in the .env file (see README).")
    return anthropic.Anthropic(api_key=settings.anthropic_api_key)


def friendly_error(e: Exception) -> str:
    """Turn an Anthropic SDK error into one plain sentence for the user."""
    import anthropic

    if isinstance(e, anthropic.AuthenticationError):
        return "Claude rejected the API key. Check ANTHROPIC_API_KEY in .env."
    if isinstance(e, anthropic.RateLimitError):
        return "Claude rate limit reached. Wait a minute and try again."
    if isinstance(e, anthropic.BadRequestError):
        if "credit balance" in str(e).lower():
            return "Your Anthropic account has no credit. Add credit at console.anthropic.com -> Billing."
        return f"Claude rejected the request: {e}"
    if isinstance(e, anthropic.APIConnectionError):
        return "Could not reach Claude. Check your internet connection."
    return f"Claude API error: {e}"


def extract_text(content: list[Any]) -> str:
    """Join the text blocks of a Claude response (skips thinking/tool blocks)."""
    return "".join(getattr(b, "text", "") for b in content if getattr(b, "type", "") == "text").strip()


def ask_claude(
    prompt: str,
    system: str = "",
    model: str | None = None,
    max_tokens: int = 16000,
    effort: str = "medium",
    client: Any = None,
) -> LLMReply:
    client = client or _claude_client()
    model = model or get_settings().default_model
    kwargs: dict[str, Any] = dict(
        model=model,
        max_tokens=max_tokens,
        messages=[{"role": "user", "content": prompt}],
        output_config={"effort": effort},
        betas=[FALLBACK_BETA],
        fallbacks="default",
    )
    if system:
        kwargs["system"] = system
    import anthropic

    try:
        response = client.beta.messages.create(**kwargs)
    except anthropic.APIError as e:
        raise LLMError(friendly_error(e)) from e

    if response.stop_reason == "refusal":
        details = getattr(response, "stop_details", None)
        reason = getattr(details, "explanation", None) or "no explanation given"
        raise LLMError(f"Claude declined this request: {reason}")

    usage = getattr(response, "usage", None)
    return LLMReply(
        text=extract_text(response.content),
        model=response.model,
        stop_reason=response.stop_reason,
        input_tokens=getattr(usage, "input_tokens", 0) or 0,
        output_tokens=getattr(usage, "output_tokens", 0) or 0,
    )


def strip_thinking(text: str) -> str:
    """Remove a reasoning model's private thinking (qwen3 etc.), which some Ollama versions leave in the text."""
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S)
    if "</think>" in text:  # opening tag missing: everything before the closing tag is thinking
        text = text.split("</think>", 1)[1]
    return text.strip()


def ollama_chat(messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None,
                model: str | None = None, http: httpx.Client | None = None, json_mode: bool = False,
                num_predict: int | None = None) -> dict[str, Any]:
    """One /api/chat call to the local Ollama server. Returns Ollama's JSON reply."""
    settings = get_settings()
    body: dict[str, Any] = {
        "model": model or settings.ollama_model,
        "messages": messages,
        "stream": False,
        "think": False,
        "options": {"num_ctx": settings.ollama_num_ctx, "temperature": 0.3},
    }
    if tools:
        body["tools"] = tools
    if json_mode:
        body["format"] = "json"  # Ollama constrains the reply to valid JSON
    if num_predict:
        body["options"]["num_predict"] = num_predict  # hard cap on reply length (stops runaway repetition)
    own = http is None
    http = http or httpx.Client(timeout=httpx.Timeout(900, connect=10))
    try:
        r = http.post(f"{settings.ollama_url}/api/chat", json=body)
    except httpx.ConnectError as e:
        raise LLMError(f"Ollama is not running at {settings.ollama_url}. Start the Ollama app and try again.") from e
    except httpx.HTTPError as e:
        raise LLMError(f"Ollama did not answer ({e.__class__.__name__}). The model may be too slow or still loading.") from e
    finally:
        if own:
            http.close()
    if r.status_code == 404:
        raise LLMError(f"Ollama has no model '{body['model']}'. Run:  ollama pull {body['model']}")
    if r.status_code >= 400:
        raise LLMError(f"Ollama error {r.status_code}: {r.text[:300]}")
    return r.json()


def ask_ollama(prompt: str, system: str = "", model: str | None = None, http: httpx.Client | None = None,
               json_mode: bool = False, num_predict: int | None = None) -> LLMReply:
    messages = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
    data = ollama_chat(messages, model=model, http=http, json_mode=json_mode, num_predict=num_predict)
    return LLMReply(
        text=strip_thinking(data.get("message", {}).get("content", "")),
        model=data.get("model", model or get_settings().ollama_model),
        stop_reason=data.get("done_reason", "stop"),
        input_tokens=data.get("prompt_eval_count", 0),
        output_tokens=data.get("eval_count", 0),
    )


def ask(prompt: str, system: str = "", model: str | None = None, provider: str | None = None, **kw: Any) -> LLMReply:
    """Plain question -> text, using PROVIDER from .env. `model` is only used for the matching provider."""
    provider = (provider or get_settings().llm_provider).lower()
    json_mode = kw.pop("json_mode", False)
    num_predict = kw.pop("num_predict", None)
    if provider == "ollama":
        return ask_ollama(prompt, system=system, model=model if model and not model.startswith("claude") else None,
                          json_mode=json_mode, num_predict=num_predict)
    # A local model name (e.g. gemma3:4b chosen for Kazakh text) must never reach Claude: use DEFAULT_MODEL then.
    return ask_claude(prompt, system=system, model=model if model and model.startswith("claude") else None, **kw)


def parse_json(text: str) -> Any:
    """Pull the first JSON object/array out of a model reply (tolerates ```json fences)."""
    fenced = re.search(r"```(?:json)?\s*(.+?)```", text, re.S)
    if fenced:
        text = fenced.group(1)
    start = min((i for i in (text.find("{"), text.find("[")) if i != -1), default=-1)
    if start == -1:
        raise LLMError("No JSON found in model reply.")
    try:
        obj, _ = json.JSONDecoder().raw_decode(text[start:])
    except json.JSONDecodeError as e:
        raise LLMError(f"Model reply was not valid JSON: {e}") from e
    return obj


def ask_json(prompt: str, system: str = "", **kw: Any) -> Any:
    system = (system + "\n\n" if system else "") + "Reply with valid JSON only, no other text."
    return parse_json(ask(prompt, system=system, json_mode=True, **kw).text)
