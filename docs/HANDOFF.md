# ExpenseFlow — Handoff

A handoff for anyone picking up ExpenseFlow: what it does, how it actually works
today, and what a deployment engineer needs to know before running it anywhere.

> **Read this over `ARCHITECTURE.md` for current reality.** `docs/ARCHITECTURE.md`
> describes the *intended* design. Several parts are not yet built or diverge from
> the code. Divergences are called out in [§6](#6-architecturemd-vs-the-code).
> Where they disagree, the code (and this document) wins.

---

## 1) What it does

A proof-of-concept expense submission and approval API. One journey: **submit an
expense → (eventually) normalise it to base currency INR → approve or reject it.**

- Submit an expense; it starts as `pending`.
- List / fetch expenses, optionally filtered by `status` or `category`.
- Approve or reject a `pending` expense. A second decision returns `409`.
- Optional: ask Claude for a short spending-insights summary.

Money is handled as **integer minor units** (paise / cents), never floats — see
`docs/adr/0001-money-as-integer-minor-units.md`.

---

## 2) How it works

### Stack
Python 3.12 · FastAPI + Uvicorn · SQLAlchemy 2.0 on SQLite · Pydantic v2 ·
python-dotenv · anthropic SDK. Optional Streamlit UI (`ui/app.py`) that talks to
the API over httpx.

### Request path
`app/main.py` builds the FastAPI app and, on startup (lifespan handler), calls
`init_db()` to create tables (`Base.metadata.create_all`, idempotent). It mounts
two routers from `app/routes.py`:

- `router` → prefix `/expenses`
- `reports_router` → prefix `/reports`

Each endpoint takes a request-scoped session via `Depends(get_db)` (`app/db.py`),
validates the body with Pydantic (`app/schemas.py`), reads/writes the single
`Expense` ORM row (`app/models.py`), and returns an `ExpenseOut` shape.

### The ORM ↔ API name bridge
The ORM stores `original_amount_minor` / `original_currency` / `base_amount_minor`.
The API exposes the simpler `amount_minor` / `currency` / `amount_base_minor`.
`_to_out()` in `routes.py` maps between them. Keep this in mind when reading logs
or the DB directly — the column names and the JSON field names differ.

### FX conversion — NOT implemented yet
This is the single most important thing to know about behaviour. In
`create_expense()`, `base_amount_minor` is set **equal to** `amount_minor`. There
is **no** currency conversion, no FX API call, and no `app/fx.py`. The audit
fields `fx_rate_micros`, `original_currency_exponent`, and `rate_fetched_at` are
**nullable and left unset**. So today, an expense submitted as `USD 12.50`
(`amount_minor: 1250`) is stored with `amount_base_minor: 1250` — i.e. treated as
if it were already INR. See the `TODO(FX)` in `routes.py`. Until that lands, base
amounts for non-INR currencies are **not real INR values**.

### Status values are lowercase
`pending`, `approved`, `rejected` — enforced by a Python `@validates` hook and a
DB `CHECK` constraint (`app/models.py`). (ARCHITECTURE.md shows uppercase; the
code is lowercase.)

### Approve / reject
`_decide()` loads the row: `404` if missing, `409` if `status != "pending"`,
otherwise it sets the new status, stamps `decided_at`, and commits. It is
intentionally **not idempotent** — re-deciding a settled expense is a hard `409`.

### Insights (`/reports/insights`)
`app/insights.py` loads every expense, builds a compact text summary, and calls
the Anthropic Messages API (`app/insights.py:_MODEL = "claude-sonnet-4-6"`,
`max_tokens=200`) for a strict-JSON `{summary, bullets[3]}` object. It is
**best-effort**: on an empty DB, any API/network error, or malformed output (after
one retry) it returns a safe default object and never raises. `ANTHROPIC_API_KEY`
is read from the environment.

---

## 3) Configuration

Loaded from a `.env` file at the project root via python-dotenv (`load_dotenv()`
is called in both `app/db.py` and `app/insights.py`).

| Variable            | Required?                     | Default                                  | Purpose |
| ------------------- | ----------------------------- | ---------------------------------------- | ------- |
| `ANTHROPIC_API_KEY` | Only for `/reports/insights`  | unset (SDK resolves / falls back)        | Auth for the Anthropic Messages API. Without it, insights returns its safe default; the rest of the API is unaffected. |
| `DATABASE_URL`      | No                            | `sqlite:///<repo>/expenseflow.db`        | SQLAlchemy URL. If it starts with `sqlite`, `check_same_thread=False` is applied automatically. |

There is **no** FX-related config (no FX host/key), because FX is not implemented.

---

## 4) Running

```bash
# Dev
python -m uvicorn app.main:app --reload
# → http://127.0.0.1:8000  (docs at /docs, schema at /openapi.json)

# Optional UI (start the API first)
API_BASE="http://127.0.0.1:8000" streamlit run ui/app.py
```

There is **no** `requirements.txt`, `pyproject.toml`, or lockfile in the repo yet.
Dependencies must be installed explicitly (see `README.md`). **Action item for
deployment:** pin dependencies into a `requirements.txt` before shipping.

Tests: `python -m pytest -q` — but **no test files are checked in**, so this
currently collects zero tests. Treat the suite as not-yet-written.

---

## 5) What a deployment engineer needs to know

**Serving**
- ASGI app object is `app.main:app`. `--reload` is **dev only** — do not use it in
  production. Run e.g. `uvicorn app.main:app --host 0.0.0.0 --port 8000`
  (optionally under a process manager, or `gunicorn -k uvicorn.workers.UvicornWorker`).
- No `if __name__ == "__main__"` runner; you must invoke uvicorn yourself.

**Database (SQLite)**
- It's a single file (`expenseflow.db` at the repo root by default). The process
  needs **write access to that file and its directory**. On a container, mount a
  **persistent, writable volume** or the data (and the file itself) is ephemeral.
- Schema is created via `create_all` on startup only. **There are no migrations**
  (no Alembic). Schema changes to a populated DB are your problem to migrate.
- SQLite is **single-writer**. Multiple uvicorn/gunicorn workers all writing the
  same file will contend and can hit "database is locked". For any real
  concurrency, plan to move to Postgres (`DATABASE_URL` makes the URL swappable,
  but SQLite-specific `connect_args` and `create_all` bootstrapping would need
  review). For the PoC, prefer a single worker.

**Networking / egress**
- `/reports/insights` makes an **outbound HTTPS call to the Anthropic API**. The
  host needs egress and a valid `ANTHROPIC_API_KEY`. It fails safe (returns the
  default object) if the key is missing or the call fails, so it won't crash the
  service — but it will also produce no real insights.

**Security posture (it's a PoC — assume nothing is hardened)**
- **No authentication or authorization** on any endpoint. Anyone who can reach it
  can submit, list, approve, and reject. Do not expose it publicly without putting
  auth + TLS in front of it.
- **No CORS configuration**, **no rate limiting**, **no HTTPS** in-process.
- **Secret hygiene:** the committed `.env` currently contains a real-looking
  `ANTHROPIC_API_KEY`. Rotate it, remove it from version control, and add `.env`
  to `.gitignore`. Inject secrets via the environment in deployment, not a
  committed file.

**Health & observability**
- Liveness/readiness probe: `GET /health` → `{"status": "ok"}`.
- Logging uses the stdlib `logging` module (insights failures log at warning /
  exception). No structured logging or metrics are configured.

**Behavioural gotchas to flag to stakeholders**
- Base (INR) amounts equal the submitted amounts until FX ships — non-INR figures
  are **not** converted. Don't build reporting on `amount_base_minor` as if it
  were true INR yet.
- `/reports/insights` sends expense summaries (base amount, category, status) to a
  third party (Anthropic). Confirm that's acceptable for the data involved.

---

## 6) ARCHITECTURE.md vs. the code

`docs/ARCHITECTURE.md` is the design intent; these parts differ from what's built:

| ARCHITECTURE.md says | The code actually does |
| --- | --- |
| FX conversion via `app/fx.py`; `502` on FX failure; `fx_rate_micros` etc. `NOT NULL` | No FX at all; `base == original`; FX fields nullable & unset; no `fx.py`; no `502` path |
| Statuses `PENDING` / `APPROVED` / `REJECTED` | Lowercase `pending` / `approved` / `rejected` |
| Response fields `original_amount_minor`, `original_currency` | API returns `amount_minor`, `currency`, `amount_base_minor` (bridged by `_to_out`) |
| `GET /expenses` returns `{ "items": [...] }` | Returns a **bare JSON array** |
| No `submitted_by` / `category` columns | Both columns **exist** and are accepted/filterable |
| (not mentioned) | `GET /reports/insights` (Anthropic) exists |
| `tests/test_expenses.py`, `.env.example` | Neither exists yet |

When updating either document, keep this table honest or delete the row you've
reconciled.
