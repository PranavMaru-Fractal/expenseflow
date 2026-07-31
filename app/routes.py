"""HTTP endpoints for ExpenseFlow (ARCHITECTURE.md §2).

Thin orchestration layer: validate the body (in ``schemas.py``), persist via the
ORM (``models.py``), and return the response shape. The ORM stores amounts under
``original_*``/``base_*`` names; the API exposes the simpler
``amount_minor``/``amount_base_minor`` names, so ``_to_out`` bridges between them.

FX conversion is not yet implemented: on write, ``base_amount_minor`` is set equal
to ``amount_minor`` and the FX-audit fields are left unset (see the TODO below).
"""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.insights import generate_insight
from app.models import Expense, utcnow_iso
from app.schemas import ExpenseCreate, ExpenseOut

router = APIRouter(prefix="/expenses", tags=["expenses"])
reports_router = APIRouter(prefix="/reports", tags=["reports"])


def _to_out(expense: Expense) -> ExpenseOut:
    """Map an ``Expense`` ORM row onto the API's ``ExpenseOut`` shape.

    Bridges the ORM's ``original_*``/``base_*`` column names onto the API's
    ``amount_minor``/``amount_base_minor`` field names.
    """
    return ExpenseOut(
        id=expense.id,
        description=expense.description,
        amount_minor=expense.original_amount_minor,
        currency=expense.original_currency,
        category=expense.category,
        submitted_by=expense.submitted_by,
        amount_base_minor=expense.base_amount_minor,
        status=expense.status,
        created_at=expense.created_at,
    )


@router.post("", response_model=ExpenseOut, status_code=status.HTTP_201_CREATED)
def create_expense(payload: ExpenseCreate, db: Session = Depends(get_db)) -> ExpenseOut:
    """Submit a new expense.

    The expense is created with ``status='pending'``. FX conversion is deferred,
    so ``base_amount_minor`` is set equal to ``amount_minor`` for now.
    """
    # TODO(FX): fetch the FX rate for `payload.currency`, compute the INR-paise
    # base amount with integer-safe round-half-up maths, and persist
    # fx_rate_micros / original_currency_exponent / rate_fetched_at (see
    # ARCHITECTURE.md §4 edge cases #1 and #2). Until then, base == original.
    expense = Expense(
        description=payload.description,
        category=payload.category,
        submitted_by=payload.submitted_by,
        original_amount_minor=payload.amount_minor,
        original_currency=payload.currency,
        base_amount_minor=payload.amount_minor,
        status="pending",
    )
    db.add(expense)
    db.commit()
    db.refresh(expense)
    return _to_out(expense)


@router.get("", response_model=list[ExpenseOut])
def list_expenses(
    db: Session = Depends(get_db),
    status_filter: str | None = Query(default=None, alias="status"),
    category: str | None = Query(default=None),
) -> list[ExpenseOut]:
    """List expenses, optionally filtered by ``status`` and/or ``category``."""
    stmt = select(Expense)
    if status_filter is not None:
        stmt = stmt.where(Expense.status == status_filter)
    if category is not None:
        stmt = stmt.where(Expense.category == category)
    expenses = db.scalars(stmt.order_by(Expense.id)).all()
    return [_to_out(e) for e in expenses]


@router.get("/{expense_id}", response_model=ExpenseOut)
def get_expense(expense_id: int, db: Session = Depends(get_db)) -> ExpenseOut:
    """Fetch a single expense by id, or return 404 if it does not exist."""
    expense = db.get(Expense, expense_id)
    if expense is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="expense not found")
    return _to_out(expense)


def _decide(expense_id: int, db: Session, new_status: str) -> ExpenseOut:
    """Transition a pending expense to ``new_status`` (approved/rejected).

    404 if the expense does not exist; 409 if it has already been decided
    (only a ``pending`` expense may be approved or rejected — ARCHITECTURE.md §4 #3).
    """
    expense = db.get(Expense, expense_id)
    if expense is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="expense not found")
    if expense.status != "pending":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"expense is already {expense.status}",
        )
    expense.status = new_status
    expense.decided_at = utcnow_iso()
    db.commit()
    db.refresh(expense)
    return _to_out(expense)


@router.post("/{expense_id}/approve", response_model=ExpenseOut)
def approve_expense(expense_id: int, db: Session = Depends(get_db)) -> ExpenseOut:
    """Approve a pending expense (404 if missing, 409 if already decided)."""
    return _decide(expense_id, db, "approved")


@router.post("/{expense_id}/reject", response_model=ExpenseOut)
def reject_expense(expense_id: int, db: Session = Depends(get_db)) -> ExpenseOut:
    """Reject a pending expense (404 if missing, 409 if already decided)."""
    return _decide(expense_id, db, "rejected")


@reports_router.get("/insights")
def spending_insights(db: Session = Depends(get_db)) -> dict:
    """Return LLM-generated insights about all recorded spending.

    Loads every expense, converts them to plain dicts (via ``ExpenseOut``), and
    delegates to ``generate_insight`` — which is best-effort and returns a safe
    default object (a ``summary`` string and three ``bullets``) rather than
    raising on any API/network error or malformed model output.
    """
    expenses = db.scalars(select(Expense).order_by(Expense.id)).all()
    expense_dicts = [_to_out(e).model_dump() for e in expenses]
    return generate_insight(expense_dicts)
