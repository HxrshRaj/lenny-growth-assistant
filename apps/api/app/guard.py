"""Public-deploy protection: per-IP limits and a small answer cache.

Both are in-process (one free instance), so they reset on restart. A chat turn spends
one call on a free-tier LLM key, so the daily cap is the one that protects the quota.
"""
import threading
import time
from collections import OrderedDict, deque

from fastapi import Request

from app.config import get_settings


class RateLimited(Exception):
    def __init__(self, detail: str, retry_after: int):
        self.detail = detail
        self.retry_after = retry_after


def client_ip(request: Request) -> str:
    """The rightmost X-Forwarded-For entry is the one our host's proxy appended (the
    address it actually saw). Entries to its left are client-supplied and spoofable,
    so they are ignored. Without the header (local dev), use the socket peer."""
    forwarded = [p.strip() for p in request.headers.get("x-forwarded-for", "").split(",") if p.strip()]
    if forwarded:
        return forwarded[-1]
    return request.client.host if request.client else "unknown"


class Limiter:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._minute: dict[str, deque[float]] = {}
        self._day: dict[str, tuple[int, int]] = {}  # ip -> (day number, count)

    def check(self, key: str) -> None:
        s = get_settings()
        now = time.time()
        today = int(now // 86400)
        with self._lock:
            if len(self._minute) > 20_000:
                self._minute.clear()
                self._day.clear()
            window = self._minute.setdefault(key, deque())
            while window and now - window[0] >= 60:
                window.popleft()
            day, count = self._day.get(key, (today, 0))
            if day != today:
                day, count = today, 0
            if count >= s.rate_limit_per_day:
                raise RateLimited(
                    f"You've asked {count} questions today, the limit for this free demo. "
                    "It resets at midnight UTC.",
                    retry_after=int((today + 1) * 86400 - now) + 1,
                )
            if len(window) >= s.rate_limit_per_minute:
                raise RateLimited(
                    "Too many questions in a minute. Wait a moment and try again.",
                    retry_after=int(60 - (now - window[0])) + 1,
                )
            window.append(now)
            self._day[key] = (day, count + 1)

    def reset(self) -> None:
        with self._lock:
            self._minute.clear()
            self._day.clear()


limiter = Limiter()


def limit_chat(request: Request) -> None:
    """FastAPI dependency for endpoints that spend an LLM call."""
    limiter.check(client_ip(request))


class AnswerCache:
    """Answers to identical first questions (no conversation history)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: OrderedDict[tuple, tuple[float, dict]] = OrderedDict()

    @staticmethod
    def key(intent: str, question: str) -> tuple:
        s = get_settings()
        model = {"anthropic": s.anthropic_model, "gemini": s.gemini_model, "ollama": s.ollama_model}.get(
            s.model_provider, ""
        )
        return (s.embedding_model, s.model_provider, model, intent, " ".join(question.lower().split()))

    def get(self, key: tuple) -> dict | None:
        ttl = get_settings().answer_cache_ttl_seconds
        with self._lock:
            hit = self._items.get(key)
            if hit is None:
                return None
            stored_at, value = hit
            if time.time() - stored_at > ttl:
                del self._items[key]
                return None
            self._items.move_to_end(key)
            return value

    def put(self, key: tuple, value: dict) -> None:
        size = get_settings().answer_cache_size
        if size <= 0:
            return
        with self._lock:
            self._items[key] = (time.time(), value)
            self._items.move_to_end(key)
            while len(self._items) > size:
                self._items.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()


answers = AnswerCache()
