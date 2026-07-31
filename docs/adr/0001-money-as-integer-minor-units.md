# ADR 0001 — Represent money as integer minor units

- **Status:** Accepted
- **Date:** 2026-07-31
- **Context tags:** money, data model, correctness

## Context

ExpenseFlow records monetary amounts, normalises them to a base currency (INR),
and later reads them back for approval and reporting. We need one representation
for money that is used consistently on the wire, in the ORM, and in the database.

The hard requirement is **exactness**: an amount that goes in must come back
identical, arithmetic (currency conversion, summing for reports) must not
accumulate error, and the same input must always produce the same stored value.
Currencies also differ in their number of decimal places (2 for USD/EUR/INR, 0
for JPY, 3 for KWD/BHD), so "amount" is meaningless without a defined scale.

## Decision

Store and transmit every monetary amount as an **integer number of the currency's
minor units** (paise, cents, etc.) — never a floating-point number.

- Wire (Pydantic): `amount_minor: int`, validated `> 0`.
- ORM / DB (`app/models.py`): `original_amount_minor`, `base_amount_minor`, and
  the FX rate as `fx_rate_micros` (`round(rate * 1_000_000)`) are all `INTEGER`,
  with a DB `CHECK (original_amount_minor > 0)` backing the application check.
- Base currency is INR; amounts are normalised to INR paise on write and
  `base_amount_minor` is the single source of truth for base value.
- Conversion to/from a human "major unit" value (e.g. `12.50`) happens **only at
  the presentation edge** (the Streamlit UI divides by 100 for display); the API
  and storage never see a float.

## Alternatives considered

1. **Floating-point (`float` / SQLite `REAL`).**
   Rejected. Binary floats cannot represent most decimal fractions exactly
   (`0.1 + 0.2 != 0.3`), so amounts drift under conversion and summation and are
   not reliably reproducible. Unacceptable for money.

2. **Decimal / `NUMERIC` (e.g. Python `Decimal`).**
   Exact, and a reasonable choice. Rejected for this PoC because SQLite has no
   native decimal type (it would be stored as text or float, reintroducing
   round-trip/serialisation questions), and because integer minor units keep the
   arithmetic trivially exact, cheap to compare/index, and unambiguous across the
   HTTP boundary without a decimal-serialisation contract. Integers are the
   simpler primitive for a system whose amounts are inherently discrete.

3. **A single fixed ×100 scale for all currencies.**
   Rejected. It silently corrupts zero-decimal (JPY) and three-decimal (KWD)
   currencies. Minor units are defined **per currency**, which is why the intended
   design also persists the currency's exponent alongside the amount.

## Consequences

**Positive**
- Exact, reproducible arithmetic; no floating-point drift in conversion or totals.
- Unambiguous wire contract — an integer needs no decimal-precision agreement.
- Efficient, exact comparison, ordering, and indexing in SQLite.
- Enforceable invariants (`amount_minor > 0`) at both the schema and API layers.

**Negative / costs**
- Every amount must be paired with a currency and its minor-unit **exponent** to
  be interpretable; a bare integer is meaningless on its own. (The schema reserves
  `original_currency_exponent` for exactly this once FX lands.)
- Presentation code must convert minor→major for humans, and any input in major
  units must be converted to minor at the boundary — a rounding step that must use
  one defined rule (round-half-up) applied at exactly one point.
- Third-party or client integrations must send/receive minor units; sending
  `12.5` where `1250` is expected is a silent 100× error, so the contract must be
  documented (it is, in `README.md`).

**Neutral / notes**
- The FX rate is stored the same way (integer `micros`) for the same reasons.
- FX conversion is not yet implemented, so `base_amount_minor` currently equals
  `amount_minor` (see `docs/HANDOFF.md`). This ADR governs the representation
  regardless of when conversion lands.
