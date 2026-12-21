"""
Turns a user message into a persisted, grounded assistant reply.

Phase 3 status: this now runs the real pipeline (router -> retrieval -> skill ->
LLM provider) via app/services/agent.py. The Phase 1 placeholder this replaced
just echoed the user's message; see agent-transcripts/phase-1-backend-core.md.
"""
import json
import uuid
from collections.abc import Callable, Iterator

from sqlalchemy import select
from sqlalchemy.orm import Session as DBSession

from app.logging_config import get_logger
from app.models import Message
from app.services import agent

logger = get_logger(__name__)


def _history_for_llm(db: DBSession, session_id: uuid.UUID) -> list[dict]:
    stmt = select(Message).where(Message.session_id == session_id).order_by(Message.created_at)
    rows = db.scalars(stmt).all()
    return [{"role": m.role, "content": m.content} for m in rows if m.role in ("user", "assistant")]


def generate_response(db: DBSession, session_id: uuid.UUID, user_content: str) -> Message:
    history = _history_for_llm(db, session_id)  # BEFORE inserting the new user message

    user_message = Message(session_id=session_id, role="user", content=user_content)
    db.add(user_message)
    db.flush()

    result = agent.run_turn(db, user_content, history)
    return _persist_reply(db, session_id, result)


def _persist_reply(db: DBSession, session_id: uuid.UUID, result: agent.AgentTurnResult) -> Message:
    assistant_message = Message(
        session_id=session_id,
        role="assistant",
        content=result.content,
        model_provider=result.model_provider,
        model_name=result.model_name,
        retrieval_hit_count=result.retrieval_hit_count,
        citations=result.citations,
        latency_ms=result.latency_ms,
        error=result.error,
    )
    db.add(assistant_message)
    db.commit()
    db.refresh(assistant_message)

    logger.info(
        "message_handled",
        session_id=str(session_id),
        intent=result.intent,
        retrieval_hit_count=result.retrieval_hit_count,
        model_provider=result.model_provider,
        latency_ms=result.latency_ms,
        had_error=result.error is not None,
        cached=result.cached,
    )
    return assistant_message


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


def stream_response(
    session_factory: Callable[[], DBSession], session_id: uuid.UUID, user_content: str
) -> Iterator[str]:
    """Server-sent events for one turn: `sources` (citations, as soon as retrieval
    finishes), `delta` (answer text pieces), then `message` (the saved assistant
    Message, same shape as the non-streaming endpoint) -- or `error`."""
    from app.schemas import MessageOut

    db = session_factory()
    try:
        history = _history_for_llm(db, session_id)
        db.add(Message(session_id=session_id, role="user", content=user_content))
        db.flush()
        for ev in agent.stream_turn(db, user_content, history):
            if ev["type"] == "sources":
                yield _sse("sources", {"intent": ev["intent"], "citations": ev["citations"]})
            elif ev["type"] == "delta":
                yield _sse("delta", {"text": ev["text"]})
            else:
                saved = _persist_reply(db, session_id, ev["result"])
                yield _sse("message", MessageOut.model_validate(saved).model_dump(mode="json"))
    except Exception:  # noqa: BLE001 -- a stream can't change its status code; send an error event
        logger.exception("stream_turn_failed", session_id=str(session_id))
        db.rollback()
        yield _sse("error", {"detail": "Something went wrong while answering. Please try again.", "code": "INTERNAL"})
    finally:
        db.close()
