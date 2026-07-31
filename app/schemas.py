"""Pydantic v2 request/response models for ExpenseFlow.

These are the API-layer shapes, distinct from the ORM model in ``app/models.py``.
Money crosses the wire as integer minor units (paise / cents) — never float.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ExpenseCreate(BaseModel):
    """Payload for submitting a new expense (before FX normalisation)."""

    description: str = Field(..., min_length=1, description="Free-text description of the expense.")
    amount_minor: int = Field(..., description="Submitted amount in the currency's minor units (must be positive).")
    currency: str = Field(..., description="ISO-4217 currency code, e.g. 'USD'.")
    category: str = Field(..., min_length=1, description="Expense category, e.g. 'travel'.")
    submitted_by: str = Field(..., min_length=1, description="Identifier of the submitting user.")

    @field_validator("amount_minor")
    @classmethod
    def _amount_must_be_positive(cls, value: int) -> int:
        """Reject non-positive amounts; money is always a positive minor-unit integer."""
        if value <= 0:
            raise ValueError("amount_minor must be positive")
        return value

    @field_validator("currency")
    @classmethod
    def _currency_must_be_three_letters(cls, value: str) -> str:
        """Normalise to upper case and require a 3-letter alphabetic ISO-4217 code."""
        code = value.strip().upper()
        if len(code) != 3 or not code.isalpha():
            raise ValueError("currency must be a 3-letter ISO-4217 code")
        return code


class ExpenseOut(BaseModel):
    """Full expense representation returned by the API, including derived fields."""

    model_config = ConfigDict(from_attributes=True)

    id: int = Field(..., description="Primary key.")
    description: str = Field(..., description="Free-text description of the expense.")
    amount_minor: int = Field(..., description="Submitted amount in the original currency's minor units.")
    currency: str = Field(..., description="ISO-4217 code of the submitted amount.")
    category: str = Field(..., description="Expense category.")
    submitted_by: str = Field(..., description="Identifier of the submitting user.")
    amount_base_minor: int = Field(..., description="Amount normalised to base currency (INR paise).")
    status: str = Field(..., description="Approval state: pending | approved | rejected.")
    created_at: str = Field(..., description="ISO-8601 UTC submission timestamp.")
