# ExpenseFlow — Architecture

A small expense submission and approval API (PoC). One user journey: **submit an expense → normalise it to base currency (INR) on write → approve or reject it.**

## Ground rules (from `CLAUDE.md`)
- Python 3.12, FastAPI + Uvicorn, SQLAlchemy on SQLite (`expenseflow.db`), httpx, pydantic v2, pytest.
- Money is stored as **integer minor units** (paise / cents) — never float.
- Base currency is **INR**. All amounts are **normalised to base on write**.
- Secrets from environment via python-dotenv — never hardcoded.
- Type hints on every function; docstrings on every endpoint.

### Confirmed design decisions
- **FX source:** `exchangerate.host`-style public API (keyless; optional API key read from env if the chosen host requires one).
- **Rate handling:** the FX rate + fetch timestamp are persisted **per expense** for audit. If the FX call fails, the write fails — no stale-rate fallback, no silent default.

---

## 1) SQLite schema — `expenses` table

One table.

| Column | Type | Constraints | Why it exists |
|---|---|---|---|
| `id` | INTEGER | PK, autoincrement | Surrogate key; stable handle for `GET`/`approve`/`reject` by id. |
| `description` | TEXT | NOT NULL | What the expense is for; the human-facing label. |
| `original_amount_minor` | INTEGER | NOT NULL, CHECK > 0 | Amount **as submitted**, in the original currency's minor units. Integer per the money rule. |
| `original_currency` | TEXT | NOT NULL, CHECK length = 3 | ISO-4217 code of the submitted amount (e.g. `USD`). Interprets `original_amount_minor` and supports audit. |
| `base_amount_minor` | INTEGER | NOT NULL, **no default** | Amount **normalised to INR paise** at write time — the field approvals/reporting read. `NOT NULL` + no default is deliberate: there is no valid "unconverted" row, so a failed FX call cannot leave a half-written amount (see edge case #2). |
| `fx_rate_micros` | INTEGER | NOT NULL | The rate used, stored as `round(rate * 1_000_000)` — an integer so we never persist a float. Keeps conversion auditable/reproducible. INR→INR is `1_000_000`. |
| `original_currency_exponent` | INTEGER | NOT NULL | Minor-unit exponent of the original currency (2 for USD/EUR, 0 for JPY, 3 for KWD). Stored so the row is self-describing and the maths is reproducible without re-consulting a table (see edge case #1). |
| `status` | TEXT | NOT NULL, DEFAULT `'PENDING'`, CHECK in (`PENDING`,`APPROVED`,`REJECTED`) | Approval state machine. CHECK enforces the enum at the DB layer. |
| `rate_fetched_at` | TEXT (ISO-8601 UTC) | NOT NULL | When the FX rate was obtained — audit + staleness visibility. |
| `created_at` | TEXT (ISO-8601 UTC) | NOT NULL | Submission time. |
| `decided_at` | TEXT (ISO-8601 UTC) | NULL | Set when the expense is approved/rejected; NULL while PENDING. |

**Notes**
- Timestamps are ISO-8601 UTC text (SQLite has no native datetime; text sorts correctly and round-trips cleanly through SQLAlchemy/pydantic).
- No base amount is ever stored as float. `base_amount_minor` is the single source of truth for INR value.
- No `submitted_by`/`category`/`approver` columns — not in the brief; addable later without disrupting this shape.

---

## 2) Endpoints

Conversion is **not** a separate endpoint — amounts are normalised on write, inside `POST /expenses`.

| Method | Path | Request body | Success response | Errors |
|---|---|---|---|---|
| `POST` | `/expenses` | `{ "description": str, "amount_minor": int>0, "currency": "USD" }` | `201` + full expense object (incl. `base_amount_minor`, `fx_rate_micros`, `status:"PENDING"`) | `422` bad body / unknown currency; `502` FX call failed |
| `GET` | `/expenses` | — | `200` + `{ "items": [expense, ...] }` | — |
| `GET` | `/expenses/{id}` | — | `200` + expense object | `404` not found |
| `POST` | `/expenses/{id}/approve` | — (empty) | `200` + expense with `status:"APPROVED"`, `decided_at` set | `404`; `409` if not PENDING |
| `POST` | `/expenses/{id}/reject` | — (empty) | `200` + expense with `status:"REJECTED"`, `decided_at` set | `404`; `409` if not PENDING |
| `GET` | `/health` | — | `200` + `{ "status": "ok" }` | — |

**Standard expense response object** (emitted by every expense-returning endpoint):
```json
{
  "id": 1,
  "description": "Client dinner",
  "original_amount_minor": 4500,
  "original_currency": "USD",
  "base_amount_minor": 378900,
  "fx_rate_micros": 84200000,
  "status": "PENDING",
  "rate_fetched_at": "2026-07-28T10:15:00Z",
  "created_at": "2026-07-28T10:15:00Z",
  "decided_at": null
}
```

`approve`/`reject` are `POST` (they mutate state — actions, not full-resource replacements), not `PUT`/`PATCH`. `GET /health` is the one endpoint beyond the brief — operational scaffolding.

---

## 3) File layout

Follows the layout in `CLAUDE.md`, plus one helper module (`fx.py`).

| File | Responsibility |
|---|---|
| `app/main.py` | Create the FastAPI app, load env via python-dotenv, create tables on startup (lifespan), include the router from `routes.py`. Thin. |
| `app/db.py` | SQLAlchemy `engine` (SQLite file `expenseflow.db`), `SessionLocal`, declarative `Base`, and a `get_db()` FastAPI dependency yielding a session. |
| `app/models.py` | The `Expense` ORM model — the table in §1. Status enum + CHECK constraints. |
| `app/schemas.py` | pydantic v2 models: `ExpenseCreate` (request), `ExpenseOut` (response), and a `ListExpensesOut` wrapper. Request validation lives here (currency shape, `amount_minor > 0`). |
| `app/routes.py` | `APIRouter` with the six endpoints. Orchestrates: validate → fetch FX → compute base → persist → return. Docstring on every endpoint. |
| `app/fx.py` | httpx client for the FX call: `get_rate(from_ccy) -> rate`, timeout, error mapping, and the ISO-4217 minor-unit exponent lookup. Isolated here to keep `routes.py` thin and to make the FX call injectable/fakeable in tests without hitting the network. *(Addition beyond the listed layout.)* |
| `tests/test_expenses.py` | pytest: submit/convert/approve/reject happy paths + the three edge cases below, using a fake FX client and a throwaway SQLite DB. |
| `.env` / `.env.example` | FX API base URL (and optional key). Read via python-dotenv; never hardcoded. `.env` git-ignored, `.env.example` committed. |

---

## 4) Edge-case decisions

### #1 — Currency minor-unit scale is not always ×100 (rounding + exponent)
Assuming every currency has 2 decimal places silently corrupts JPY (0 decimals) and KWD/BHD (3 decimals), and naive float multiplication by the rate produces off-by-one paise.

**Decision:** store `original_currency_exponent` per row and drive conversion off an explicit ISO-4217 exponent table in `fx.py`. Convert with integer-safe maths and a **single, defined rounding rule** (round-half-up) at exactly one point:
```
base_amount_minor = round(original_amount_minor / 10^exp_from × rate × 10^2)
```
Because `fx_rate_micros` and the exponent are persisted, any stored amount is reproducible and auditable. INR→INR short-circuits to rate `1_000_000` and skips the network call entirely.

### #2 — FX API down/slow/garbage at submit time: what happens to `base_amount_minor`?
**Decision: nothing is written; there is no such thing as an unconverted row.** The request path is strictly ordered:

1. Validate body → 2. Fetch FX rate (`fx.py`, explicit httpx timeout) → 3. Compute `base_amount_minor` → 4. **Only then** insert the row.

If step 2 fails (timeout / non-2xx / unparseable body), a typed error is raised **before any DB write is attempted** and mapped to **`502`**, so no row is created and `base_amount_minor` is never assigned a placeholder, `0`, or `NULL`. Unknown currency fails earlier at step 1 as **`422`**. Because `base_amount_minor` is `NOT NULL` with no default (§1), the schema itself makes a rate-less row impossible — the failure mode is "submission rejected," never "expense saved with a wrong/missing base amount." The client retries safely since nothing was persisted. There is **no stale-rate fallback and no silent default** — normalisation on write is mandatory or the write does not happen. INR→INR skips the FX call, so base-currency submissions are unaffected by an FX outage.

### #3 — Can an already-approved expense be approved again?
**Decision: no — only a `PENDING` expense can be decided; any second decision returns `409 Conflict`.** Approving an `APPROVED` row, approving a `REJECTED` row, or two approvals racing must never flip a settled decision or double-fire side effects.

An explicit state machine with a single legal edge — `PENDING → APPROVED` and `PENDING → REJECTED`, nothing else — implemented as a **guarded conditional UPDATE**:
```sql
UPDATE expenses SET status = :new, decided_at = :now
WHERE id = :id AND status = 'PENDING';
```
- rowcount **1** → transition succeeded → `200` + updated expense.
- rowcount **0** → id doesn't exist, or it's already decided. Disambiguate with a follow-up read: not found → `404`; found but non-PENDING → **`409 Conflict`** with the current status in the message.

This is intentionally **not** idempotent (re-approving does not return a cheerful `200`): a hard `409` prevents an approval from silently overwriting a prior rejection, and vice versa. The guarded `WHERE` also resolves concurrency — under SQLite's single-writer model exactly one racing decision matches `status='PENDING'`; the other sees rowcount 0 and gets `409`. The DB-level `CHECK` on `status` backstops the enum against any other write path.

---

## Verification (once implemented)
- `python -m pytest -q` — happy paths (submit→convert→approve, submit→reject) + one test per edge case: JPY/KWD exponent rounding, FX failure yields `502` with **no** persisted row, double-approve yields `409`. Tests inject a fake FX client (no network).
- Manual smoke: `python -m uvicorn app.main:app --reload`, then `POST /expenses` (USD) and confirm `base_amount_minor`/`fx_rate_micros`; `POST /expenses/{id}/approve`; repeat approve → expect `409`.
