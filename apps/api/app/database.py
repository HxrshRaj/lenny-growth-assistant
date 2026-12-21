"""
SQLAlchemy engine/session setup. Sync engine on purpose (see architecture.md):
FastAPI runs sync `def` endpoints in a threadpool automatically, which keeps the
DB layer simple and makes Alembic migrations straightforward.
"""
from collections.abc import Generator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings

settings = get_settings()

engine = create_engine(settings.database_url, pool_pre_ping=True, future=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)


class Base(DeclarativeBase):
    pass


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def get_session_factory():
    """For streaming endpoints, which open their own session inside the response
    body (a yield-dependency's session may already be closed by then)."""
    return SessionLocal
