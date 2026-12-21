"""
The agent orchestrator: router -> retrieval -> skill -> LLM provider. This is the
single place that ties Phase 2 (retrieval) and Phase 3 (provider abstraction +
skills) together. See docs/architecture.md "agent routing" for the design
rationale (deterministic router, why no LLM-driven tool-calling).
"""
import re
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session as DBSession

from app.config import get_settings
from app.logging_config import get_logger
from app.services import router as intent_router
from app.guard import answers
from app.services.context import build_citations, format_context_block
from app.services.llm import LLMProviderError, complete, model_name_for, stream
from app.services.retrieval import retrieve
from app.services.skills import artifact, qa, ship30

logger = get_logger(__name__)

HISTORY_TURNS_FOR_QA = 6  # last N messages included as conversation context for follow-ups

_ANY_FENCE_RE = re.compile(r"```([a-zA-Z]*)\n?([\s\S]*?)\n?```")


def _normalize_artifact_fence(text: str, fence_lang: str) -> str:
    """The artifact skills instruct the model to wrap its output in ```html or
    ```markdown, but smaller/local models don't reliably comply -- observed live:
    a real response used a bare ``` fence with no language tag, which the
    frontend's fence-detection regex would silently miss entirely (the artifact
    would just never open). Fixed at the source rather than only loosening the
    frontend regex: if the model produced *some* fenced block, force its tag to
    the correct type; if it produced no fence at all, wrap the whole reply."""
    match = _ANY_FENCE_RE.search(text)
    if match:
        body = match.group(2)
        return text[: match.start()] + f"```{fence_lang}\n{body}\n```" + text[match.end() :]
    return f"Here's the generated artifact:\n\n```{fence_lang}\n{text.strip()}\n```"


@dataclass
class AgentTurnResult:
    content: str
    model_provider: str | None
    model_name: str | None
    retrieval_hit_count: int
    citations: list[dict[str, Any]]
    latency_ms: int
    error: str | None
    intent: str
    cached: bool = False


QUOTA_MESSAGE = (
    "⚠️ The free model quota for this demo is used up for now, so I can't write an answer. "
    "The sources below were still retrieved from the transcripts. Try again later (free-tier "
    "quotas reset daily), or run the assistant locally with Ollama."
)


@dataclass
class PreparedTurn:
    intent: intent_router.Intent
    hits: list
    citations: list[dict[str, Any]]
    system: str
    messages: list[dict]
    max_tokens: int
    cache_key: tuple | None = None
    started: float = field(default_factory=time.monotonic)


def prepare_turn(db: DBSession, user_message: str, history: list[dict]) -> PreparedTurn:
    settings = get_settings()
    intent = intent_router.classify_intent(user_message)
    hits = retrieve(db, user_message)
    context_block = format_context_block(hits)
    citations = build_citations(hits)

    logger.info(
        "agent_turn_routed",
        intent=intent.value,
        retrieval_hit_count=len(hits),
        model_provider=settings.model_provider,
    )
    if not hits:
        logger.info("retrieval_empty", query_preview=user_message[:120])

    # Output budgets are skill-specific: a QA answer is a paragraph or two,
    # while a Ship 30 essay needs room for ~1,250 words (~1,700 tokens) and an
    # artifact needs room for a full document. On the local provider this also
    # directly bounds how long CPU generation takes -- see
    # docs/architecture.md sec 8c for the measured trade-off.
    if intent == intent_router.Intent.SHIP30_ESSAY:
        system = ship30.build_system_prompt()
        messages = ship30.build_messages(context_block, user_message)
        max_tokens = 2200
    elif intent == intent_router.Intent.ARTIFACT_MARKDOWN:
        system = artifact.MARKDOWN_SYSTEM_PROMPT
        messages = artifact.build_messages(context_block, user_message)
        max_tokens = 1500
    elif intent == intent_router.Intent.ARTIFACT_HTML:
        system = artifact.HTML_SYSTEM_PROMPT
        messages = artifact.build_messages(context_block, user_message)
        max_tokens = 1500
    else:
        system = qa.SYSTEM_PROMPT
        recent_history = history[-HISTORY_TURNS_FOR_QA:]
        messages = qa.build_messages(context_block, recent_history, user_message)
        max_tokens = 600

    # These budgets are tuned for the local provider's CPU latency. Cloud
    # providers (Anthropic, Gemini) have no such constraint, and some cloud
    # models spend part of the token budget on internal reasoning before the
    # visible answer -- observed live: a real Gemini 3.6 response truncated
    # mid-sentence at 600 tokens with no error, because reasoning tokens ate
    # most of the budget. Give cloud providers real headroom.
    if settings.model_provider != "ollama":
        max_tokens = max(max_tokens * 4, 2000)

    # Only stand-alone questions are cached: with history, the same words can mean
    # something else. Retrieval still ran above, so citations are always fresh.
    cache_key = answers.key(intent.value, user_message) if not history and hits else None
    return PreparedTurn(intent, hits, citations, system, messages, max_tokens, cache_key)


def _finalize_text(intent: intent_router.Intent, text: str) -> str:
    # Guarantee the fence tag the frontend depends on -- don't just trust the
    # model followed the "```html"/"```markdown" instruction (see
    # agent-transcripts/phase-5-frontend.md for the real case this caught).
    if intent == intent_router.Intent.ARTIFACT_HTML:
        return _normalize_artifact_fence(text, "html")
    if intent == intent_router.Intent.ARTIFACT_MARKDOWN:
        return _normalize_artifact_fence(text, "markdown")
    return text


def _cached_result(turn: PreparedTurn) -> AgentTurnResult | None:
    if turn.cache_key is None:
        return None
    hit = answers.get(turn.cache_key)
    if hit is None:
        return None
    logger.info("agent_turn_cache_hit", intent=turn.intent.value)
    return AgentTurnResult(
        content=hit["content"],
        model_provider=hit["model_provider"],
        model_name=hit["model_name"],
        retrieval_hit_count=len(turn.hits),
        citations=turn.citations,
        latency_ms=int((time.monotonic() - turn.started) * 1000),
        error=None,
        intent=turn.intent.value,
        cached=True,
    )


def _error_result(turn: PreparedTurn, e: LLMProviderError, partial: str = "") -> AgentTurnResult:
    logger.error("agent_turn_provider_error", provider=e.provider, detail=e.detail, code=e.code, intent=turn.intent.value)
    if e.code == "quota":
        content, error = QUOTA_MESSAGE, f"quota_exhausted: {e.detail}"
    else:
        content = f"⚠️ I couldn't reach the {e.provider} model provider, so I can't answer this turn.\n\nDetails: {e.detail}"
        error = e.detail
    if partial:
        content = partial + "\n\n" + content
    return AgentTurnResult(
        content=content,
        model_provider=e.provider,
        model_name=None,
        retrieval_hit_count=len(turn.hits),
        citations=turn.citations,
        latency_ms=int((time.monotonic() - turn.started) * 1000),
        error=error,
        intent=turn.intent.value,
    )


def _success_result(turn: PreparedTurn, text: str, provider: str, model_name: str) -> AgentTurnResult:
    text = _finalize_text(turn.intent, text)
    latency_ms = int((time.monotonic() - turn.started) * 1000)
    logger.info(
        "agent_turn_completed",
        intent=turn.intent.value,
        model_provider=provider,
        model_name=model_name,
        latency_ms=latency_ms,
    )
    if turn.cache_key is not None and text.strip():
        answers.put(turn.cache_key, {"content": text, "model_provider": provider, "model_name": model_name})
    return AgentTurnResult(
        content=text,
        model_provider=provider,
        model_name=model_name,
        retrieval_hit_count=len(turn.hits),
        citations=turn.citations,
        latency_ms=latency_ms,
        error=None,
        intent=turn.intent.value,
    )


def run_turn(db: DBSession, user_message: str, history: list[dict]) -> AgentTurnResult:
    settings = get_settings()
    turn = prepare_turn(db, user_message, history)
    cached = _cached_result(turn)
    if cached is not None:
        return cached
    try:
        result = complete(turn.system, turn.messages, settings, max_tokens=turn.max_tokens)
    except LLMProviderError as e:
        return _error_result(turn, e)
    return _success_result(turn, result.text, result.provider, result.model_name)


def stream_turn(db: DBSession, user_message: str, history: list[dict]) -> Iterator[dict]:
    """Yields {"type": "sources", ...} once retrieval is done, then {"type": "delta",
    "text": ...} pieces, and finally {"type": "result", "result": AgentTurnResult}.
    The result's content is authoritative (artifact fences are normalized there)."""
    settings = get_settings()
    turn = prepare_turn(db, user_message, history)
    yield {"type": "sources", "intent": turn.intent.value, "citations": turn.citations}

    cached = _cached_result(turn)
    if cached is not None:
        yield {"type": "delta", "text": cached.content}
        yield {"type": "result", "result": cached}
        return

    pieces: list[str] = []
    try:
        for piece in stream(turn.system, turn.messages, settings, max_tokens=turn.max_tokens):
            pieces.append(piece)
            yield {"type": "delta", "text": piece}
    except LLMProviderError as e:
        yield {"type": "result", "result": _error_result(turn, e, partial="".join(pieces))}
        return
    yield {
        "type": "result",
        "result": _success_result(turn, "".join(pieces), settings.model_provider, model_name_for(settings)),
    }
