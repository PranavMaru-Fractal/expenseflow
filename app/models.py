"""ORM models for ExpenseFlow.

Defines the single ``expenses`` table from docs/ARCHITECTURE.md §1. Money is
stored as integer minor units (paise / cents) — never float. Timestamps are
ISO-8601 UTC text (SQLite has no native datetime type).
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import CheckConstraint, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, validates

from app.db import Base

# Allowed status values (lowercase). Enforced both at the DB layer via a CHECK
# constraint and in Python via the validator below.
ALLOWED_STATUSES: tuple[str, ...] = ("pending", "approved", "rejected")


def utcnow_iso() -> str:
    """Return the current UTC time as an ISO-8601 string, e.g. ``2026-07-28T10:15:00Z``."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


class Expense(Base):
    """A submitted expense, normalised to base currency (INR) on write."""

    __tablename__ = "expenses"

    __table_args__ = (
        # Money must be positive; currency is a 3-char ISO-4217 code; status is a
        # closed set. These back up the application-layer validation at the DB.
        CheckConstraint("original_amount_minor > 0", name="ck_expenses_amount_positive"),
        CheckConstraint("length(original_currency) = 3", name="ck_expenses_currency_len"),
        CheckConstraint(
            "status IN ('pending', 'approved', 'rejected')",
            name="ck_expenses_status_enum",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    description: Mapped[str] = mapped_column(String, nullable=False)

    # Expense category (e.g. "travel"). Not in the original ARCHITECTURE.md §1
    # shape; added so the API can accept and filter by category.
    category: Mapped[str] = mapped_column(String, nullable=False)
    # Identifier of the submitting user. Also an addition beyond §1.
    submitted_by: Mapped[str] = mapped_column(String, nullable=False)

    # Amount as submitted, in the original currency's minor units.
    original_amount_minor: Mapped[int] = mapped_column(Integer, nullable=False)
    # ISO-4217 code of the submitted amount (e.g. "USD").
    original_currency: Mapped[str] = mapped_column(String(3), nullable=False)

    # Amount normalised to INR paise at write time. Currently set equal to
    # original_amount_minor until FX conversion lands (see routes.py TODO).
    base_amount_minor: Mapped[int] = mapped_column(Integer, nullable=False)

    # FX-audit fields from ARCHITECTURE.md §1. Nullable for now: FX conversion is
    # deferred, so these are left unset until the FX call is implemented.
    # The FX rate used, stored as round(rate * 1_000_000) so it is never a float.
    fx_rate_micros: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    # Minor-unit exponent of the original currency (2 USD/EUR, 0 JPY, 3 KWD).
    original_currency_exponent: Mapped[int | None] = mapped_column(
        Integer, nullable=True, default=None
    )

    # Approval state machine: pending -> approved | rejected.
    status: Mapped[str] = mapped_column(
        String,
        nullable=False,
        default="pending",
        server_default="pending",
    )

    # When the FX rate was obtained (audit + staleness visibility). Nullable
    # until FX conversion is implemented (see fx_rate_micros above).
    rate_fetched_at: Mapped[str | None] = mapped_column(String, nullable=True, default=None)
    # Submission time; defaults to now at insert.
    created_at: Mapped[str] = mapped_column(String, nullable=False, default=utcnow_iso)
    # Set when approved/rejected; NULL while pending.
    decided_at: Mapped[str | None] = mapped_column(String, nullable=True, default=None)

    @validates("status")
    def _validate_status(self, _key: str, value: str) -> str:
        """Reject any status outside the allowed set before it reaches the DB."""
        if value not in ALLOWED_STATUSES:
            raise ValueError(
                f"invalid status {value!r}; must be one of {ALLOWED_STATUSES}"
            )
        return value

    def __repr__(self) -> str:
        """Compact developer-facing representation."""
        return (
            f"<Expense id={self.id} status={self.status!r} "
            f"base_amount_minor={self.base_amount_minor}>"
        )
