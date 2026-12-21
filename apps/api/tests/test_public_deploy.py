"""Free public deploy: per-IP limits, answer cache, quota message, SSE streaming,
knowledge-base health. The LLM is faked; retrieval and the DB are real."""
import json

import pytest

from app.config import get_settings
from app.database import get_session_factory
from app.guard import RateLimited, answers, client_ip, limiter
from app.main import app
from app.services import agent
from app.services.llm import LLMProviderError, LLMResult


class _Req:
    def __init__(self, xff=None, host="10.0.0.1"):
        self.headers = {"x-forwarded-for": xff} if xff else {}
        self.client = type("C", (), {"host": host})()


def test_client_ip_uses_the_proxy_appended_entry():
    assert client_ip(_Req()) == "10.0.0.1"
    # A client can prepend anything; only the rightmost entry came from our proxy.
    assert client_ip(_Req("1.2.3.4, 203.0.113.9")) == "203.0.113.9"


def test_limiter_per_minute_and_per_day(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "rate_limit_per_minute", 2)
    monkeypatch.setattr(s, "rate_limit_per_day", 3)
    limiter.check("a")
    limiter.check("a")
    with pytest.raises(RateLimited, match="in a minute"):
        limiter.check("a")
    limiter.check("b")  # other IPs unaffected
    limiter.reset()
    monkeypatch.setattr(s, "rate_limit_per_minute", 100)
    for _ in range(3):
        limiter.check("c")
    with pytest.raises(RateLimited, match="today") as e:
        limiter.check("c")
    assert e.value.retry_after > 0


def test_chat_endpoint_returns_structured_429(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "rate_limit_per_minute", 1)
    monkeypatch.setattr(agent, "complete", lambda *a, **k: LLMResult("ok", "gemini", "g"))
    sid = client.post("/sessions", json={}).json()["id"]
    assert client.post(f"/sessions/{sid}/messages", json={"content": "hi"}).status_code == 201
    resp = client.post(f"/sessions/{sid}/messages", json={"content": "hi again"})
    assert resp.status_code == 429
    assert resp.json()["code"] == "RATE_LIMITED"
    assert int(resp.headers["Retry-After"]) > 0


def test_quota_error_gives_friendly_message(client, monkeypatch):
    def boom(*a, **k):
        raise LLMProviderError("gemini", "free tier used up", code="quota")

    monkeypatch.setattr(agent, "complete", boom)
    sid = client.post("/sessions", json={}).json()["id"]
    body = client.post(f"/sessions/{sid}/messages", json={"content": "How do I price?"}).json()
    assert "free model quota" in body["content"]
    assert body["error"].startswith("quota_exhausted")


def _fake_hits(monkeypatch):
    """A cache key needs retrieval hits; fake them so the test doesn't need ingestion."""
    from types import SimpleNamespace

    from app.services.retrieval import RetrievedChunk

    chunk = SimpleNamespace(
        episode_slug="ep", guest="G", title="T", source_url="https://youtu.be/x&t=5s",
        start_timestamp="00:00:05", text="some text",
    )
    monkeypatch.setattr(agent, "retrieve", lambda db, q: [RetrievedChunk(chunk=chunk, score=0.8)])


def test_answer_cache_serves_repeat_first_questions(db_session, monkeypatch):
    _fake_hits(monkeypatch)
    calls = []

    def fake_complete(*a, **k):
        calls.append(1)
        return LLMResult("cached answer", "gemini", "g")

    monkeypatch.setattr(agent, "complete", fake_complete)
    first = agent.run_turn(db_session, "What is PMF?", [])
    second = agent.run_turn(db_session, "  what is   PMF? ", [])
    assert (first.cached, second.cached) == (False, True)
    assert second.content == "cached answer" and len(calls) == 1
    # With history the question is contextual: never served from cache.
    third = agent.run_turn(db_session, "What is PMF?", [{"role": "user", "content": "earlier"}])
    assert third.cached is False and len(calls) == 2


def test_errors_are_not_cached(db_session, monkeypatch):
    _fake_hits(monkeypatch)

    def boom(*a, **k):
        raise LLMProviderError("gemini", "down")

    monkeypatch.setattr(agent, "complete", boom)
    agent.run_turn(db_session, "Q?", [])
    assert answers.get(answers.key("qa", "Q?")) is None


def _events(text: str) -> list[tuple[str, dict]]:
    out = []
    for block in text.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines())
        out.append((lines["event"], json.loads(lines["data"])))
    return out


def test_stream_endpoint_emits_sources_deltas_then_saved_message(client, db_session, monkeypatch):
    _fake_hits(monkeypatch)
    monkeypatch.setattr(agent, "stream", lambda *a, **k: iter(["Hello ", "world"]))
    app.dependency_overrides[get_session_factory] = lambda: (lambda: db_session)
    sid = client.post("/sessions", json={}).json()["id"]
    resp = client.post(f"/sessions/{sid}/messages/stream", json={"content": "Say hi"})
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    events = _events(resp.text)
    kinds = [e[0] for e in events]
    assert kinds == ["sources", "delta", "delta", "message"]
    assert events[0][1]["citations"][0]["start_timestamp"] == "00:00:05"
    saved = events[-1][1]
    assert saved["content"] == "Hello world" and saved["role"] == "assistant"
    listed = client.get(f"/sessions/{sid}/messages").json()
    assert [m["role"] for m in listed] == ["user", "assistant"]


def test_stream_keeps_partial_text_on_midstream_failure(client, db_session, monkeypatch):
    _fake_hits(monkeypatch)

    def flaky(*a, **k):
        yield "Partial"
        raise LLMProviderError("gemini", "quota", code="quota")

    monkeypatch.setattr(agent, "stream", flaky)
    app.dependency_overrides[get_session_factory] = lambda: (lambda: db_session)
    sid = client.post("/sessions", json={}).json()["id"]
    events = _events(client.post(f"/sessions/{sid}/messages/stream", json={"content": "x"}).text)
    saved = events[-1][1]
    assert saved["content"].startswith("Partial") and "free model quota" in saved["content"]


def test_stream_404_for_unknown_session(client):
    resp = client.post("/sessions/00000000-0000-0000-0000-000000000000/messages/stream", json={"content": "x"})
    assert resp.status_code == 404


def test_health_reports_knowledge_base_and_embedding(client):
    body = client.get("/health").json()
    assert body["knowledge_base"] in ("ok", "empty", "model_mismatch", "unknown")
    assert body["embedding"] == "fastembed:BAAI/bge-small-en-v1.5"


def test_health_flags_model_mismatch(client, db_session):
    from sqlalchemy import text

    db_session.execute(text("DELETE FROM kb_meta"))
    db_session.execute(text("INSERT INTO kb_meta (key, value) VALUES ('embedding', 'other:model')"))
    has_chunks = db_session.execute(text("SELECT EXISTS (SELECT 1 FROM chunks)")).scalar()
    body = client.get("/health").json()
    assert body["knowledge_base"] == ("model_mismatch" if has_chunks else "empty")
    if has_chunks:
        assert body["status"] == "degraded"


def test_config_offers_starter_questions(client):
    body = client.get("/config").json()
    assert len(body["starter_questions"]) >= 3
    assert body["rate_limit_per_day"] > 0
