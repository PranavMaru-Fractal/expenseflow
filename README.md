# ExpenseFlow API

A small expense submission and approval service. It's a proof of concept, not a
production system.

## What it does

ExpenseFlow models one user journey: **submit an expense, then approve or reject
it.**

- **Submit** an expense (amount, currency, category, description, submitter). It
  is created with status `pending`.
- **Normalise to a base currency.** Base currency is INR. Every expense carries
  both its original amount and a base amount. Money is stored and exchanged as
  **integer minor units** (paise / cents) — never floats.
- **List / fetch** expenses, optionally filtered by status or category.
- **Approve or reject** a pending expense. Only a `pending` expense can be
  decided; a second decision is rejected with `409 Conflict`.
- **Spending insights** — an optional endpoint that asks Claude (Anthropic
  Messages API) for a short JSON summary of recorded spending. It is best-effort:
  on any API/network error or malformed output it returns a safe default object
  instead of failing.

> **FX status:** currency conversion is not implemented yet. On write,
> `base_amount_minor` is set equal to `amount_minor`, and the FX-audit fields
> (`fx_rate_micros`, `original_currency_exponent`, `rate_fetched_at`) are left
> unset. See the `TODO(FX)` in `app/routes.py`.

## Stack

- **Python 3.12**
- **FastAPI** + **Uvicorn** (ASGI server)
- **SQLAlchemy 2.0** ORM on **SQLite** (file: `expenseflow.db`)
- **Pydantic v2** for request/response models
- **python-dotenv** for configuration
- **anthropic** SDK for the insights endpoint
- **httpx** (used by the optional Streamlit UI to call the API)
- **Streamlit** — optional front-end in `ui/app.py`
- **pytest** for tests

### Layout

```
app/
  main.py       # FastAPI app + lifespan (creates tables on startup) + /health
  db.py         # engine, session factory, Base, get_db(), init_db()
  models.py     # Expense ORM model (the single `expenses` table)
  schemas.py    # Pydantic ExpenseCreate / ExpenseOut
  routes.py     # all endpoint logic (expenses + reports routers)
  insights.py   # LLM spending insights (Anthropic Messages API)
ui/app.py       # optional Streamlit front-end
docs/ARCHITECTURE.md
expenseflow.db  # SQLite database (created automatically)
```

## Setup (Windows)

Requires Python 3.12. These use the `py` launcher and PowerShell.

```powershell
# From the project root
py -3.12 -m venv .venv
.venv\Scripts\Activate.ps1        # PowerShell
# .venv\Scripts\activate.bat      # or, in cmd.exe

python -m pip install --upgrade pip
```

There is no `requirements.txt` in the repo yet, so install the dependencies
directly (these are the packages the code actually imports):

```powershell
pip install fastapi uvicorn "pydantic>=2" sqlalchemy python-dotenv anthropic httpx streamlit pytest
```

> If PowerShell blocks the activation script with an execution-policy error, run
> `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass` in that shell and
> activate again.

## Configuration (`.env`)

Configuration is read from environment variables, loaded from a `.env` file at
the project root via python-dotenv. Never hardcode secrets.

Create `.env` with:

```dotenv
# Required only for the /reports/insights endpoint (Anthropic Messages API).
ANTHROPIC_API_KEY=sk-ant-...

# Optional. Defaults to a SQLite file (expenseflow.db) at the project root.
# DATABASE_URL=sqlite:///C:/path/to/expenseflow.db
```

Notes:

- `ANTHROPIC_API_KEY` is only needed for `/reports/insights`. Without it, the
  rest of the API works normally, and the insights endpoint returns its safe
  default object.
- `DATABASE_URL` overrides the database location. If unset, ExpenseFlow uses a
  SQLite file named `expenseflow.db` next to the `app/` directory. Tables are
  created automatically on startup.

## Running the server

```powershell
python -m uvicorn app.main:app --reload
```

The API listens on <http://127.0.0.1:8000> by default. Interactive docs:

- Swagger UI: <http://127.0.0.1:8000/docs>
- OpenAPI schema: <http://127.0.0.1:8000/openapi.json>

### Optional: the Streamlit UI

The UI is a thin front-end over the API. Start the API first (above), then:

```powershell
# API_BASE tells the UI where the API is (defaults to http://127.0.0.1:8000)
$env:API_BASE = "http://127.0.0.1:8000"
streamlit run ui/app.py
```

## Running the tests

```powershell
python -m pytest -q
```

> Note: no test files are checked in yet, so this currently collects zero tests.
> Tests should live under a `tests/` directory following the project convention.

## Endpoint reference

Base URL: `http://127.0.0.1:8000`. All request and response bodies are JSON.
Amounts are **integer minor units** (paise / cents).

### `GET /health`

Liveness probe.

- **200** → `{"status": "ok"}`

---

### `POST /expenses`

Submit a new expense. Created with `status: "pending"`; `amount_base_minor` is
set equal to `amount_minor` (FX conversion deferred).

**Request body** (`ExpenseCreate`):

| Field          | Type   | Rules                                                        |
| -------------- | ------ | ------------------------------------------------------------ |
| `description`  | string | non-empty                                                    |
| `amount_minor` | int    | must be **positive** (minor units, e.g. `1250` = 12.50)      |
| `currency`     | string | 3-letter alphabetic ISO-4217 code; normalised to upper case  |
| `category`     | string | non-empty                                                    |
| `submitted_by` | string | non-empty                                                    |

**Responses**

- **201 Created** → an `ExpenseOut` object (see below).
- **422 Unprocessable Entity** → validation failure (e.g. non-positive amount,
  bad currency code, empty field).

**Example**

```bash
curl -X POST http://127.0.0.1:8000/expenses \
  -H "Content-Type: application/json" \
  -d '{
        "description": "Taxi to airport",
        "amount_minor": 1250,
        "currency": "USD",
        "category": "travel",
        "submitted_by": "alice"
      }'
```

---

### `GET /expenses`

List expenses, ordered by `id`.

**Query parameters** (both optional)

| Param      | Type   | Effect                          |
| ---------- | ------ | ------------------------------- |
| `status`   | string | filter by exact status          |
| `category` | string | filter by exact category        |

**Responses**

- **200 OK** → a JSON array of `ExpenseOut` objects.

**Example**

```bash
curl "http://127.0.0.1:8000/expenses?status=pending&category=travel"
```

---

### `GET /expenses/{expense_id}`

Fetch a single expense by id.

**Responses**

- **200 OK** → an `ExpenseOut` object.
- **404 Not Found** → `{"detail": "expense not found"}`.

---

### `POST /expenses/{expense_id}/approve`

Approve a pending expense. Sets `status: "approved"` and stamps `decided_at`.

**Responses**

- **200 OK** → the updated `ExpenseOut`.
- **404 Not Found** → `{"detail": "expense not found"}`.
- **409 Conflict** → `{"detail": "expense is already <status>"}` when the expense
  is not `pending`.

---

### `POST /expenses/{expense_id}/reject`

Reject a pending expense. Sets `status: "rejected"` and stamps `decided_at`.
Same response codes as `approve`.

---

### `GET /reports/insights`

LLM-generated insights over all recorded spending. Best-effort: always returns
`200` with the object below, even on API/network errors or an empty database
(it substitutes a safe default).

**Response** (200)

```json
{
  "summary": "A one-sentence summary of the spending.",
  "bullets": ["insight one", "insight two", "insight three"]
}
```

`bullets` always contains exactly three strings.

---

### The `ExpenseOut` object

Returned by the create, list, get, approve, and reject endpoints.

| Field               | Type   | Description                                             |
| ------------------- | ------ | ------------------------------------------------------- |
| `id`                | int    | Primary key.                                            |
| `description`       | string | Free-text description.                                  |
| `amount_minor`      | int    | Submitted amount in the original currency's minor units.|
| `currency`          | string | ISO-4217 code of the submitted amount.                  |
| `category`          | string | Expense category.                                       |
| `submitted_by`      | string | Identifier of the submitting user.                      |
| `amount_base_minor` | int    | Amount normalised to base currency (INR paise).         |
| `status`            | string | `pending` \| `approved` \| `rejected`.                  |
| `created_at`        | string | ISO-8601 UTC submission timestamp.                      |

**Example**

```json
{
  "id": 1,
  "description": "Taxi to airport",
  "amount_minor": 1250,
  "currency": "USD",
  "category": "travel",
  "submitted_by": "alice",
  "amount_base_minor": 1250,
  "status": "pending",
  "created_at": "2026-07-31T10:15:00Z"
}
```
