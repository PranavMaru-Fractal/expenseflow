"""ExpenseFlow application entrypoint.

Creates the FastAPI app, ensures the database tables exist on startup (via the
lifespan handler), and mounts the router from ``app/routes.py``. Kept thin per
ARCHITECTURE.md §3 — all endpoint logic lives in ``routes.py``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.db import init_db
from app.routes import reports_router, router as expenses_router


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Create database tables on startup (idempotent)."""
    init_db()
    yield


app = FastAPI(title="ExpenseFlow API", version="0.1.0", lifespan=lifespan)
app.include_router(expenses_router)
app.include_router(reports_router)


@app.get("/health", tags=["ops"])
def health() -> dict[str, str]:
    """Liveness probe (ARCHITECTURE.md §2)."""
    return {"status": "ok"}
