"""
Model-provider abstraction. This is the ONLY module that knows how to actually talk
to Anthropic, Gemini, or Ollama -- everything upstream (agent.py, skills) calls
`complete(system, messages)` and gets back a provider-agnostic `LLMResult`.
Switching MODEL_PROVIDER in .env changes which branch runs; no other code changes.
"""
import json
from collections.abc import Iterator
from dataclasses import dataclass

import httpx

from app.config import Settings, get_settings
from app.logging_config import get_logger

logger = get_logger(__name__)


class LLMProviderError(Exception):
    """Raised for any provider failure (missing key, unreachable, timeout, API
    error). Always caught by the caller and turned into a structured error
    response -- never allowed to crash the request."""

    def __init__(self, provider: str, detail: str, code: str = "provider_error"):
        self.provider = provider
        self.detail = detail
        # "quota" = the provider's free-tier quota or rate limit is used up (HTTP 429).
        self.code = code
        super().__init__(f"[{provider}] {detail}")


@dataclass
class LLMResult:
    text: str
    provider: str
    model_name: str


def complete(
    system: str, messages: list[dict], settings: Settings | None = None, max_tokens: int = 800
) -> LLMResult:
    """messages: [{"role": "user"|"assistant", "content": str}, ...]

    max_tokens: output budget. Callers set this per-skill -- a QA answer needs far
    fewer tokens than a ~1,250-word Ship 30 essay or a full HTML artifact, and on
    the local provider a smaller budget also means less time spent generating on
    constrained CPU hardware."""
    settings = settings or get_settings()

    if settings.model_provider == "anthropic":
        return _complete_anthropic(system, messages, settings, max_tokens)
    elif settings.model_provider == "gemini":
        return _complete_gemini(system, messages, settings, max_tokens)
    elif settings.model_provider == "ollama":
        return _complete_ollama(system, messages, settings, max_tokens)
    else:
        raise LLMProviderError(settings.model_provider, f"Unknown model provider '{settings.model_provider}'")


def _complete_anthropic(system: str, messages: list[dict], settings: Settings, max_tokens: int) -> LLMResult:
    if not settings.anthropic_api_key:
        raise LLMProviderError(
            "anthropic",
            "ANTHROPIC_API_KEY is not set. Add it to .env, or switch MODEL_PROVIDER to 'ollama'.",
        )
    try:
        import anthropic

        client = anthropic.Anthropic(api_key=settings.anthropic_api_key)
        resp = client.messages.create(
            model=settings.anthropic_model,
            max_tokens=max_tokens,
            system=system,
            messages=messages,
        )
        text = "".join(block.text for block in resp.content if block.type == "text")
        return LLMResult(text=text, provider="anthropic", model_name=settings.anthropic_model)
    except LLMProviderError:
        raise
    except Exception as e:  # noqa: BLE001 -- any SDK/network error becomes a structured provider error
        logger.error("anthropic_call_failed", error=str(e))
        raise LLMProviderError("anthropic", f"Anthropic API call failed: {e}") from e


GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta"


def _complete_gemini(system: str, messages: list[dict], settings: Settings, max_tokens: int) -> LLMResult:
    if not settings.gemini_api_key:
        raise LLMProviderError(
            "gemini",
            "GEMINI_API_KEY is not set. Add it to .env, or switch MODEL_PROVIDER to 'ollama'.",
        )
    # Gemini uses "user"/"model" roles (not "user"/"assistant") and a separate
    # top-level systemInstruction field rather than a system-role message.
    contents = [
        {"role": "model" if m["role"] == "assistant" else "user", "parts": [{"text": m["content"]}]}
        for m in messages
    ]
    payload = {
        "system_instruction": {"parts": [{"text": system}]},
        "contents": contents,
        "generationConfig": {"maxOutputTokens": max_tokens},
    }
    url = f"{GEMINI_API_BASE}/models/{settings.gemini_model}:generateContent"
    try:
        resp = httpx.post(
            url,
            params={"key": settings.gemini_api_key},
            json=payload,
            timeout=60.0,
        )
        resp.raise_for_status()
        data = resp.json()
        candidates = data.get("candidates") or []
        if not candidates:
            # Gemini returns 200 with no candidates when it blocks a response on
            # safety grounds -- surface that distinctly rather than as empty text.
            reason = data.get("promptFeedback", {}).get("blockReason", "unknown")
            raise LLMProviderError("gemini", f"Gemini returned no candidates (blockReason: {reason}).")
        parts = candidates[0].get("content", {}).get("parts", [])
        text = "".join(p.get("text", "") for p in parts)
        return LLMResult(text=text, provider="gemini", model_name=settings.gemini_model)
    except LLMProviderError:
        raise
    except httpx.ConnectError as e:
        logger.error("gemini_unreachable")
        raise LLMProviderError("gemini", "Could not reach the Gemini API (network/DNS issue).") from e
    except httpx.TimeoutException as e:
        logger.error("gemini_timeout")
        raise LLMProviderError("gemini", "Gemini API call timed out after 60s.") from e
    except httpx.HTTPStatusError as e:
        logger.error("gemini_http_error", status=e.response.status_code, body=e.response.text[:500])
        raise _gemini_http_error(e.response.status_code, e.response.text) from e


def _complete_ollama(system: str, messages: list[dict], settings: Settings, max_tokens: int) -> LLMResult:
    payload = {
        "model": settings.ollama_model,
        "messages": [{"role": "system", "content": system}, *messages],
        "stream": False,
        # Ollama defaults num_ctx to 2048 regardless of what the model actually
        # supports, silently truncating/starving longer prompts (discovered live:
        # a 5-chunk RAG prompt returned HTTP 200 with an empty completion -- no
        # error, just nothing, because the truncated context left no room to
        # generate). Explicitly request the model's real context window instead.
        "options": {"num_ctx": settings.ollama_num_ctx, "num_predict": max_tokens},
    }
    try:
        resp = httpx.post(
            f"{settings.ollama_base_url}/api/chat",
            json=payload,
            timeout=settings.ollama_timeout_seconds,
        )
        resp.raise_for_status()
        data = resp.json()
        text = data.get("message", {}).get("content", "")
        return LLMResult(text=text, provider="ollama", model_name=settings.ollama_model)
    except httpx.ConnectError as e:
        logger.error("ollama_unreachable", base_url=settings.ollama_base_url)
        raise LLMProviderError(
            "ollama",
            f"Ollama is not reachable at {settings.ollama_base_url}. Is 'ollama serve' running?",
        ) from e
    except httpx.TimeoutException as e:
        logger.error("ollama_timeout", base_url=settings.ollama_base_url)
        raise LLMProviderError("ollama", f"Ollama timed out after {settings.ollama_timeout_seconds}s.") from e
    except httpx.HTTPStatusError as e:
        logger.error("ollama_http_error", status=e.response.status_code, body=e.response.text[:500])
        raise LLMProviderError(
            "ollama",
            f"Ollama returned HTTP {e.response.status_code}. Is model '{settings.ollama_model}' pulled? "
            f"(`ollama pull {settings.ollama_model}`)",
        ) from e


def _gemini_http_error(status: int, body: str) -> LLMProviderError:
    if status == 429:
        return LLMProviderError("gemini", "The Gemini free-tier quota is used up for now.", code="quota")
    detail = body[:300]
    if status in (401, 403):
        detail = "Invalid or unauthorized GEMINI_API_KEY."
    return LLMProviderError("gemini", f"Gemini API returned HTTP {status}: {detail}")


# ---------------------------------------------------------------------------
# Streaming. Same contract as complete(), but yields text pieces as they arrive.
# Raises LLMProviderError before the first piece if the call can't start; a failure
# mid-stream is raised too, and callers keep whatever text already arrived.
# ---------------------------------------------------------------------------
def stream(system: str, messages: list[dict], settings: Settings | None = None, max_tokens: int = 800) -> Iterator[str]:
    settings = settings or get_settings()
    if settings.model_provider == "gemini":
        yield from _stream_gemini(system, messages, settings, max_tokens)
    elif settings.model_provider == "ollama":
        yield from _stream_ollama(system, messages, settings, max_tokens)
    elif settings.model_provider == "anthropic":
        yield from _stream_anthropic(system, messages, settings, max_tokens)
    else:
        raise LLMProviderError(settings.model_provider, f"Unknown model provider '{settings.model_provider}'")


def model_name_for(settings: Settings) -> str:
    return {
        "anthropic": settings.anthropic_model,
        "gemini": settings.gemini_model,
        "ollama": settings.ollama_model,
    }.get(settings.model_provider, "")


def _stream_gemini(system: str, messages: list[dict], settings: Settings, max_tokens: int) -> Iterator[str]:
    if not settings.gemini_api_key:
        raise LLMProviderError("gemini", "GEMINI_API_KEY is not set. Add it to .env, or switch MODEL_PROVIDER to 'ollama'.")
    contents = [
        {"role": "model" if m["role"] == "assistant" else "user", "parts": [{"text": m["content"]}]} for m in messages
    ]
    payload = {
        "system_instruction": {"parts": [{"text": system}]},
        "contents": contents,
        "generationConfig": {"maxOutputTokens": max_tokens},
    }
    url = f"{GEMINI_API_BASE}/models/{settings.gemini_model}:streamGenerateContent"
    try:
        with httpx.stream(
            "POST", url, params={"key": settings.gemini_api_key, "alt": "sse"}, json=payload, timeout=60.0
        ) as resp:
            if resp.status_code >= 400:
                resp.read()
                logger.error("gemini_http_error", status=resp.status_code, body=resp.text[:500])
                raise _gemini_http_error(resp.status_code, resp.text)
            for line in resp.iter_lines():
                if not line.startswith("data:"):
                    continue
                data = json.loads(line[5:].strip() or "{}")
                for cand in data.get("candidates") or []:
                    for part in cand.get("content", {}).get("parts", []):
                        if part.get("text") and not part.get("thought"):
                            yield part["text"]
    except LLMProviderError:
        raise
    except httpx.ConnectError as e:
        raise LLMProviderError("gemini", "Could not reach the Gemini API (network/DNS issue).") from e
    except httpx.TimeoutException as e:
        raise LLMProviderError("gemini", "Gemini API call timed out after 60s.") from e


def _stream_ollama(system: str, messages: list[dict], settings: Settings, max_tokens: int) -> Iterator[str]:
    payload = {
        "model": settings.ollama_model,
        "messages": [{"role": "system", "content": system}, *messages],
        "stream": True,
        "options": {"num_ctx": settings.ollama_num_ctx, "num_predict": max_tokens},
    }
    try:
        with httpx.stream(
            "POST", f"{settings.ollama_base_url}/api/chat", json=payload, timeout=settings.ollama_timeout_seconds
        ) as resp:
            if resp.status_code >= 400:
                raise LLMProviderError(
                    "ollama",
                    f"Ollama returned HTTP {resp.status_code}. Is model '{settings.ollama_model}' pulled?",
                )
            for line in resp.iter_lines():
                if not line.strip():
                    continue
                piece = json.loads(line).get("message", {}).get("content", "")
                if piece:
                    yield piece
    except LLMProviderError:
        raise
    except httpx.ConnectError as e:
        raise LLMProviderError(
            "ollama", f"Ollama is not reachable at {settings.ollama_base_url}. Is 'ollama serve' running?"
        ) from e
    except httpx.TimeoutException as e:
        raise LLMProviderError("ollama", f"Ollama timed out after {settings.ollama_timeout_seconds}s.") from e


def _stream_anthropic(system: str, messages: list[dict], settings: Settings, max_tokens: int) -> Iterator[str]:
    if not settings.anthropic_api_key:
        raise LLMProviderError(
            "anthropic", "ANTHROPIC_API_KEY is not set. Add it to .env, or switch MODEL_PROVIDER to 'ollama'."
        )
    try:
        import anthropic

        client = anthropic.Anthropic(api_key=settings.anthropic_api_key)
        with client.messages.stream(
            model=settings.anthropic_model, max_tokens=max_tokens, system=system, messages=messages
        ) as s:
            yield from s.text_stream
    except Exception as e:  # noqa: BLE001
        code = "quota" if getattr(e, "status_code", None) == 429 else "provider_error"
        raise LLMProviderError("anthropic", f"Anthropic API call failed: {e}", code=code) from e
