"""Streamlit front-end for the ExpenseFlow API.

A thin UI over the FastAPI service: submit a new expense, browse existing
expenses in a table, and generate LLM spending insights. All calls go through
``httpx`` to the base URL in the ``API_BASE`` environment variable (default
``http://127.0.0.1:8000``). Connection/timeout failures are surfaced as a
friendly message rather than a stack trace, so the UI stays usable when the API
is down.

Run with: ``streamlit run ui/app.py`` (start the API separately with
``python -m uvicorn app.main:app --reload``).
"""

from __future__ import annotations

import os

import httpx
import streamlit as st

API_BASE = os.getenv("API_BASE", "http://127.0.0.1:8000")

# A short, fixed timeout keeps the UI responsive when the API is slow/unreachable.
_TIMEOUT = 30.0


def _api_url(path: str) -> str:
    """Join the configured base URL with an API path."""
    return f"{API_BASE.rstrip('/')}{path}"


def _request(method: str, path: str, *, json: dict | None = None):
    """Call the API, returning ``(response, error_message)``.

    On a connection or timeout failure the response is ``None`` and
    ``error_message`` is a friendly string to show the user. Otherwise
    ``error_message`` is ``None`` and the caller inspects ``response.status_code``
    (a non-2xx HTTP status is a normal response, not a transport error).
    """
    try:
        response = httpx.request(method, _api_url(path), json=json, timeout=_TIMEOUT)
        return response, None
    except httpx.RequestError:
        return None, (
            f"Couldn't reach the ExpenseFlow API at {API_BASE}. "
            "Make sure it's running "
            "(e.g. `python -m uvicorn app.main:app --reload`)."
        )


def _explain_http_error(response: httpx.Response) -> str:
    """Turn a non-2xx response into a readable one-line message.

    Prefers FastAPI's ``{"detail": ...}`` body (including 422 validation lists)
    and falls back to the raw text.
    """
    try:
        detail = response.json().get("detail")
    except ValueError:
        detail = None
    if isinstance(detail, list):  # 422 validation errors
        parts = []
        for err in detail:
            loc = " → ".join(str(p) for p in err.get("loc", []) if p != "body")
            parts.append(f"{loc}: {err.get('msg', '')}".strip(": "))
        detail = "; ".join(parts)
    return f"API returned {response.status_code}: {detail or response.text}"


def _format_minor(minor: int) -> str:
    """Format integer minor units (paise / cents) as a two-decimal string.

    Display only — the API always keeps money as integer minor units.
    """
    return f"{minor / 100:,.2f}"


def _format_rupees(minor: int) -> str:
    """Format INR minor units as rupees for display, e.g. ``₹1,234.50``."""
    return f"₹{_format_minor(minor)}"


# Clear, colour-coded labels for the API's raw status strings.
_STATUS_LABELS = {
    "pending": "🟡 Pending",
    "approved": "🟢 Approved",
    "rejected": "🔴 Rejected",
}


def _status_label(status: str) -> str:
    """Human-friendly label for an expense status, with a safe fallback."""
    return _STATUS_LABELS.get(status, status.capitalize() if status else "—")


st.set_page_config(page_title="ExpenseFlow", page_icon="💸")
st.title("💸 ExpenseFlow")
st.caption(
    "Submit an expense, convert it to base currency (INR), and track its "
    f"approval status.  ·  API: {API_BASE}"
)

# Track an in-flight submission so the submit button can be disabled while the
# request runs (Streamlit reruns top-to-bottom, so we drive this via session).
st.session_state.setdefault("submitting", False)
st.session_state.setdefault("pending_expense", None)


# --- Submit a new expense --------------------------------------------------
st.header("Submit an expense")

# Outcome of the previous submission, stashed across the rerun that re-enables
# the button. Pop it so it shows once, then clears.
_result = st.session_state.pop("submit_result", None)

with st.form("new_expense", clear_on_submit=True):
    amount = st.number_input(
        "Amount", min_value=0.0, value=0.0, step=1.0, format="%.2f"
    )
    st.caption("Amount in the currency's main unit — e.g. 12.50 for $12.50.")
    currency = st.text_input("Currency", value="USD", max_chars=3)
    category = st.text_input("Category", placeholder="travel")
    description = st.text_input("Description", placeholder="Taxi to airport")
    submitted_by = st.text_input("Submitted by", placeholder="alice")
    submitted = st.form_submit_button(
        "Submitting…" if st.session_state.submitting else "Submit expense",
        disabled=st.session_state.submitting,
    )

if _result is not None:
    level, message = _result
    getattr(st, level)(message)

if st.session_state.submitting and st.session_state.pending_expense is not None:
    # In-flight: the button is rendered disabled above; make the call, stash the
    # outcome, then rerun to re-enable the form and show the result.
    with st.spinner("Submitting expense…"):
        response, error = _request(
            "POST", "/expenses", json=st.session_state.pending_expense
        )
    if error:
        st.session_state.submit_result = ("error", error)
    elif response.status_code == 201:
        created = response.json()
        st.session_state.submit_result = (
            "success",
            f"Submitted expense #{created['id']} — {_status_label(created['status'])}.",
        )
    else:
        st.session_state.submit_result = ("error", _explain_http_error(response))
    st.session_state.submitting = False
    st.session_state.pending_expense = None
    st.rerun()
elif submitted:
    # The API stores money as integer minor units (paise / cents); convert the
    # major-unit amount the user typed.
    amount_minor = round(amount * 100)
    if amount_minor <= 0:
        st.warning("Amount must be greater than zero.")
    elif not (currency and category and description and submitted_by):
        st.warning("Please fill in every field.")
    else:
        st.session_state.pending_expense = {
            "amount_minor": amount_minor,
            "currency": currency,
            "category": category,
            "description": description,
            "submitted_by": submitted_by,
        }
        st.session_state.submitting = True
        st.rerun()


# --- Existing expenses -----------------------------------------------------
st.header("Existing expenses")

response, error = _request("GET", "/expenses")
if error:
    st.error(error)
elif response.status_code == 200:
    expenses = response.json()
    if not expenses:
        st.info("No expenses yet. Submit one above to get started.")
    else:
        rows = [
            {
                "ID": e["id"],
                "Description": e["description"],
                "Category": e["category"],
                "Amount": f"{_format_minor(e['amount_minor'])} {e['currency']}",
                "Base (INR)": _format_rupees(e["amount_base_minor"]),
                "Status": _status_label(e["status"]),
                "Submitted by": e["submitted_by"],
                "Created": e["created_at"],
            }
            for e in expenses
        ]
        st.dataframe(rows, use_container_width=True, hide_index=True)
else:
    st.error(_explain_http_error(response))


# --- Insights --------------------------------------------------------------
st.header("Spending insights")

if st.button("Generate insights"):
    response, error = _request("GET", "/reports/insights")
    if error:
        st.error(error)
    elif response.status_code == 200:
        insight = response.json()
        st.subheader(insight.get("summary", ""))
        for bullet in insight.get("bullets", []):
            st.markdown(f"- {bullet}")
    else:
        st.error(_explain_http_error(response))
