import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings
from app.errors import register_exception_handlers
from app.logging_config import configure_logging, get_logger
from app.routers import sessions, system, voice, webhooks

configure_logging()
logger = get_logger(__name__)
settings = get_settings()


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("app_startup", model_provider=settings.model_provider, environment=settings.environment)
    # Load the embedding model before accepting requests. A cold free instance
    # otherwise pays the load on the first chat (and, with the old PyTorch backend,
    # two concurrent first requests once crashed with "Cannot copy out of meta
    # tensor" -- see agent-transcripts/phase-3-agent-layer.md).
    from app.services.embeddings import get_embedder

    get_embedder()
    logger.info("embedding_model_preloaded")
    yield


app = FastAPI(title="Lenny Growth Assistant API", version="0.1.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

register_exception_handlers(app)


SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
}


@app.middleware("http")
async def log_requests(request: Request, call_next):
    start = time.monotonic()
    response = await call_next(request)
    for k, v in SECURITY_HEADERS.items():
        response.headers.setdefault(k, v)
    duration_ms = int((time.monotonic() - start) * 1000)
    logger.info(
        "request_handled",
        method=request.method,
        path=request.url.path,
        status_code=response.status_code,
        duration_ms=duration_ms,
    )
    return response


app.include_router(system.router)
app.include_router(sessions.router)
app.include_router(webhooks.router)
app.include_router(voice.router)
