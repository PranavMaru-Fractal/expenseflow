"""Database wiring: engine, session factory, declarative base, and helpers.

SQLAlchemy 2.0 on SQLite (file: ``expenseflow.db``) for the PoC. The database
URL may be overridden via the ``DATABASE_URL`` environment variable (loaded from
``.env`` via python-dotenv); it defaults to a SQLite file at the project root.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

# Load environment variables from .env before reading any of them.
load_dotenv()

# Default to a SQLite file at the repository root, next to app/.
_DEFAULT_DB_PATH: Path = Path(__file__).resolve().parent.parent / "expenseflow.db"
DATABASE_URL: str = os.getenv("DATABASE_URL", f"sqlite:///{_DEFAULT_DB_PATH}")

# SQLite requires check_same_thread=False so the connection can be shared across
# FastAPI's threadpool; the argument is invalid for other backends.
_connect_args: dict[str, object] = (
    {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}
)

engine: Engine = create_engine(
    DATABASE_URL,
    connect_args=_connect_args,
    echo=False,
    future=True,
)

# expire_on_commit=False keeps attributes readable after commit, so endpoints can
# serialise a returned ORM object without triggering a reload on a closed session.
SessionLocal: sessionmaker[Session] = sessionmaker(
    bind=engine,
    autoflush=False,
    autocommit=False,
    expire_on_commit=False,
)


class Base(DeclarativeBase):
    """Declarative base class for all ORM models."""


def get_db() -> Iterator[Session]:
    """Yield a request-scoped database session, closing it when the request ends.

    Intended for use as a FastAPI dependency (``db: Session = Depends(get_db)``).
    """
    db: Session = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db() -> None:
    """Create all tables registered on ``Base.metadata`` (idempotent).

    Imports the models module for its side effect of registering the ORM models
    on ``Base.metadata`` before ``create_all`` runs.
    """
    from app import models  # noqa: F401  (registers models on Base.metadata)

    Base.metadata.create_all(bind=engine)
