# ExpenseFlow — Production Gap Analysis

An audit of the current code against a production bar. ExpenseFlow is a
proof-of-concept; this document is the checklist to close before it handles real
expense data with real users.

**Classification**
- **Blocking** — must be fixed before any production exposure (security,
  data-integrity, or "can't operate it" gaps).
- **Deferrable** — real gaps, acceptable to ship behind a plan/ticket if
  consciously accepted; revisit before scale or before broadening exposure.

Effort estimates are rough engineering time for a single developer, excluding
review/rollout.

## Summary

| # | Area | Gap severity | Verdict | Effort |
|---|------|-------------|---------|--------|
| 1 | Authentication & key rotation | Critical | **Blocking** | 3–5 d |
| 2 | Input validation | Moderate | Deferrable | 1–2 d |
| 3 | Rate limiting | High | **Blocking** | 1–2 d |
| 4 | Observability & logging | High | **Blocking** | 2–4 d |
| 5 | Error handling | Moderate | Deferrable | 1–2 d |
| 6 | DB migrations & pooling | High | **Blocking** | 2–4 d |
| 7 | Secrets management | Critical | **Blocking** | 0.5–1 d |
| 8 | Tests & coverage | High | **Blocking** | 3–5 d |
| 9 | Deployment & health checks | Moderate | Deferrable | 2–3 d |
| 10 | Data privacy (expense data) | High | **Blocking** | 2–4 d |

Blocking total: rough order of **2–3 engineer-weeks** before first production
exposure, plus the deferrable items as fast-follows.

---

## 1) Authentication & key rotation — **Blocking** · 3–5 d

**Gap.** There is **no authentication or authorization** on any endpoint
(`app/main.py`, `app/routes.py` mount routers with no security dependency).
Anyone who can reach the service can submit, list, read, approve, and reject any
expense. `approve`/`reject` — the money-authority actions — are completely open,
and there is no notion of an actor: `submitted_by` is a free-text string the
caller sets, and there is no "approver" identity at all. There is no API-key or
token scheme, so nothing to rotate.

**To close.** Add an auth layer (FastAPI dependency): at minimum an API key or
JWT/OIDC bearer per caller; ideally distinguish submitter vs. approver roles so a
user can't approve their own expense. Record the authenticated approver identity
on decision. Define a key/token rotation procedure (overlapping validity, no
downtime).

---

## 2) Input validation — Deferrable · 1–2 d

**Gap.** Basic validation exists and is reasonable: `amount_minor > 0`, currency
normalised to a 3-letter alphabetic ISO-4217 shape, non-empty `description` /
`category` / `submitted_by` (`app/schemas.py`), backed by DB `CHECK` constraints
(`app/models.py`). Gaps are at the edges:
- No **upper bound** on `amount_minor` (accepts absurd/overflow-scale values).
- Currency is shape-checked but **not validated against the real ISO-4217 set**
  (`"ZZZ"` passes).
- No **max length** on free-text fields → unbounded storage / log-injection
  surface.
- `status`/`category` query filters are unvalidated free text (harmless given the
  ORM parameterises, but a bad `status` silently returns `[]` rather than a 4xx).

**To close.** Add max amount + string-length bounds, validate currency against an
enum/allowlist, and reject unknown `status` filter values with `422`.

---

## 3) Rate limiting — **Blocking** · 1–2 d

**Gap.** No rate limiting or request quotas anywhere. This matters more than usual
because `GET /reports/insights` triggers an **outbound, paid Anthropic API call**
(`app/insights.py`) on every request — an unauthenticated caller can drive cost
and latency at will (a financial-DoS vector), and the write endpoints can be
flooded. Blocking primarily because of the cost-amplification on insights.

**To close.** Per-client rate limiting (e.g. SlowAPI/`limits`, or at the
gateway/reverse proxy). Apply a stricter budget to `/reports/insights` and
consider caching/debouncing it. Enforce a global concurrency/timeout ceiling on
the Anthropic call path.

---

## 4) Observability & logging — **Blocking** · 2–4 d

**Gap.** No logging configuration (`logging.basicConfig`/dictConfig is never
called), so `app/insights.py`'s `logger.warning/exception` calls go to the root
logger's defaults and are effectively invisible in a real deployment. No request
logging, no request/correlation IDs, no metrics, no tracing, no error reporting
(e.g. Sentry). Operating this blind — you cannot answer "is it up, how slow, what
failed" — is a blocking operational gap.

**To close.** Configure structured (JSON) logging with levels; add access logging
with request IDs; emit basic metrics (request rate/latency/error rate, insights
call count/cost/failures); wire an error-reporting sink. Ensure logs **never**
contain secrets or full expense PII (see §10).

---

## 5) Error handling — Deferrable · 1–2 d

**Gap.** The happy paths and the modelled errors are handled cleanly: `404` for
missing, `409` for a non-`pending` decision, `422` from Pydantic, and insights is
robust (retry-once then safe fallback, never raises). Remaining gaps:
- No global exception handler → an unexpected error returns a default `500` with a
  framework stack context and no correlation ID.
- DB writes (`db.commit()`) are not wrapped for `IntegrityError`/`OperationalError`
  (e.g. SQLite "database is locked") → surfaces as an opaque `500`.
- No request timeouts on the server side.

**To close.** Add an app-level exception handler returning a consistent error
envelope with a correlation ID; catch and map DB errors; set server timeouts.

---

## 6) Database migrations & pooling — **Blocking** · 2–4 d

**Gap.** Schema is created only via `Base.metadata.create_all` at startup
(`app/db.py:init_db`). There is **no migration tool** (no Alembic) — any change to
a populated schema has no forward path and risks data loss. Storage is **SQLite**,
a single-writer embedded DB: it does not pool meaningfully, and multiple
workers/processes writing the same file contend and raise "database is locked".
There are also **no indexes** beyond the primary key, so `status`/`category`
filters are full scans. Blocking for production concurrency and for safe schema
evolution.

**To close.** Introduce Alembic and baseline the current schema. For anything
beyond a single-user PoC, move to a server DB (PostgreSQL) with SQLAlchemy
connection pooling configured (`pool_size`, `max_overflow`, `pool_pre_ping`); the
`DATABASE_URL` override already makes the URL swappable, but the SQLite-specific
`connect_args` and `create_all` bootstrap need revisiting. Add indexes on
`status` and `category`.

---

## 7) Secrets management — **Blocking** · 0.5–1 d

**Gap.** `ANTHROPIC_API_KEY` lives in a plaintext `.env` at the repo root, and
**there is no `.gitignore`** — `.env` is currently untracked but is one `git add .`
away from being committed. The key in it looks live. Secrets are loaded only from
`.env`/env vars; there is no secrets manager, no rotation, no scoping.

**To close (fast).** Add `.gitignore` covering `.env` (+ `*.db`, `.venv`);
**rotate the exposed key immediately** (assume it's compromised); commit a
`.env.example` with placeholders. For production, inject secrets from the platform
(env from a secrets manager / vault), not a file, and document rotation.

---

## 8) Tests & coverage — **Blocking** · 3–5 d

**Gap.** There are **no test files** in the repo; `python -m pytest -q` collects
zero tests. Coverage is effectively 0%. The money/approval logic — the exact place
correctness matters most (positive-amount enforcement, `pending → approved/rejected`
transition, `409` on re-decide, `404` paths, insights fallback behaviour) — is
entirely unverified. Blocking: shipping money-handling code with no automated
tests is not acceptable at a production bar.

**To close.** Add a `tests/` suite with a throwaway SQLite DB and a FastAPI
`TestClient`: happy paths (submit → list/get → approve/reject), the `409`
double-decision, `404`s, validation `422`s, and insights with a **mocked**
Anthropic client (no network). Wire coverage reporting and a CI gate.

---

## 9) Deployment & health checks — Deferrable · 2–3 d

**Gap.** A `GET /health` liveness probe exists (good). But there is **no
dependency manifest** (no `requirements.txt`/`pyproject`/lockfile), so builds are
unreproducible; no container/build definition; no readiness probe distinct from
liveness (health doesn't check the DB); startup runs `create_all` implicitly
rather than a controlled migration step; and `--reload` (dev) is the only
documented run command. Deferrable only because none of it is a live-traffic
security/integrity risk — but it blocks a *repeatable* deploy.

**To close.** Pin dependencies (lockfile) and add a container image; add a
readiness endpoint that checks the DB; define the production run command
(uvicorn/gunicorn workers, no `--reload`); make schema application an explicit
migration step (ties to §6).

---

## 10) Data privacy for expense data — **Blocking** · 2–4 d

**Gap.** Expense records are personal/financial data (amounts, categories,
descriptions, `submitted_by`). Current handling has several privacy gaps:
- **Third-party disclosure:** `GET /reports/insights` sends every expense's
  amount/category/status to Anthropic (`app/insights.py`) with no consent gate,
  data-processing agreement check, or opt-out — and, being unauthenticated (§1),
  anyone can trigger that egress.
- **No access control** on read → any caller can list all expenses (§1).
- **At rest:** the SQLite file is unencrypted; no retention or deletion policy;
  free-text `description` may capture PII with no minimisation.
- **In logs:** with logging unconfigured/unaudited (§4), there's no guarantee PII
  stays out of logs.

**To close.** Gate/authorise who can read expenses and trigger insights; confirm
the Anthropic data-processing terms (and minimise/aggregate what's sent, or make
it opt-in); define retention + deletion (right-to-erasure) handling; encrypt data
at rest (disk/volume encryption at minimum); and add explicit PII-scrubbing rules
to logging.

---

## Recommended order

1. **§7 Secrets** (hours — rotate key, add `.gitignore`) — stop the bleeding.
2. **§1 Auth** + **§3 Rate limiting** — close the open door and the cost/DoS vector.
3. **§10 Data privacy** — depends on §1; gate reads and insights egress.
4. **§8 Tests** — lock in correctness before further change.
5. **§6 Migrations/DB** + **§4 Observability** — operability and scale.
6. **§2, §5, §9** deferrables — fast-follows before broadening exposure.
