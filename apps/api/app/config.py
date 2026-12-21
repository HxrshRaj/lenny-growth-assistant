"""
Central app configuration. Every value here can be overridden by an env var of the
same name (see /.env.example at the repo root). This is the single place the
model-provider toggle lives -- routers/services read `settings.model_provider`,
never an env var directly, so switching providers never touches application code.
"""
from functools import lru_cache
from typing import Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # --- Database ---
    database_url: str = "postgresql+psycopg://lenny:lenny@localhost:5432/lenny"

    @field_validator("database_url")
    @classmethod
    def _use_psycopg_driver(cls, url: str) -> str:
        # Neon and most hosts hand out postgres:// or postgresql:// strings. Without a
        # driver suffix SQLAlchemy picks psycopg2, which isn't installed, so a pasted
        # string would crash at startup. psycopg 3 accepts sslmode/channel_binding as is.
        for prefix in ("postgres://", "postgresql://"):
            if url.startswith(prefix):
                return "postgresql+psycopg://" + url[len(prefix):]
        return url

    # --- Model provider toggle (the whole point of Phase 3) ---
    # "anthropic" -> cloud Claude via Anthropic API
    # "gemini"    -> cloud Gemini via Google's Generative Language API
    # "ollama"    -> local Ollama server
    model_provider: Literal["anthropic", "gemini", "ollama"] = "ollama"

    anthropic_api_key: str | None = None
    anthropic_model: str = "claude-sonnet-5"

    gemini_api_key: str | None = None
    gemini_model: str = "gemini-2.5-flash"

    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "llama3.2:3b"
    ollama_timeout_seconds: float = 240.0
    # Ollama silently defaults num_ctx to 2048 even when the underlying model
    # supports more -- see llm.py::_complete_ollama for the real failure this
    # caused (HTTP 200, empty completion, no error at all). 4096 matches this
    # build's default local model; raise it if you swap in a larger-context model.
    ollama_num_ctx: int = 4096

    # --- Retrieval ---
    # fastembed (ONNX, no PyTorch; fits a 512 MB instance) or sentence-transformers.
    # Changing either means re-running ingestion: vectors from different models
    # don't mix. Both defaults are 384-dim, matching the chunks.embedding column.
    embedding_backend: Literal["fastembed", "sentence-transformers"] = "fastembed"
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    embedding_cache_dir: str = ""  # fastembed model cache; empty = library default
    # 3, not 5: measured live on this build's local model (3.8B, CPU, 4096 ctx) --
    # 5 chunks pushed prompt processing past even a 240s timeout. 3 chunks keeps
    # answers grounded (still multiple independent sources) while actually being
    # answerable in reasonable time on constrained local hardware. Cloud providers
    # have no such constraint; this is a local-path-driven default, documented as
    # a real, measured trade-off in docs/architecture.md, not an arbitrary guess.
    retrieval_top_k: int = 3
    # Cosine-similarity floor; below it a chunk is "no hit". Model-specific: bge-small
    # scores everything higher than MiniLM did (its old floor was 0.15). Measured on
    # the full index: off-topic questions topped out at 0.50-0.65, the 30 eval
    # questions all scored 0.68 or more (eval/README.md). 0.6 drops most off-topic retrieval
    # without cutting real questions.
    retrieval_min_score: float = 0.6

    # --- Vector backend: "pgvector" (default, Postgres) or "chroma" (ChromaDB). ---
    # With "chroma", ids are Postgres chunk ids and rows are hydrated from Postgres,
    # so run `python -m app.chroma_sync` (from apps/api) after ingestion.
    vector_backend: Literal["pgvector", "chroma"] = "pgvector"
    chroma_path: str = "./.chroma"

    # --- Automation webhook (n8n / Make / Zapier). Empty secret = endpoint disabled. ---
    webhook_secret: str = ""

    # --- Voice (Whisper via faster-whisper) ---
    whisper_model: str = "base.en"

    # --- Public-deploy protection ---
    # Per client IP. A chat turn costs one LLM call on a free-tier key, so the daily
    # cap matters more than the per-minute one.
    rate_limit_per_minute: int = 6
    rate_limit_per_day: int = 40
    # Identical first questions (no history) are answered from an in-memory cache.
    answer_cache_size: int = 256
    answer_cache_ttl_seconds: int = 6 * 3600

    # --- CORS ---
    cors_origins: str = "http://localhost:5173"

    # --- App ---
    log_level: str = "INFO"
    environment: str = "development"

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
