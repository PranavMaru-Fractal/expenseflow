"""LLM-generated spending insights via the Anthropic Messages API.

Given a list of expense dicts, ``generate_insight`` builds a compact text summary
(base amount, category, status) and asks Claude for a strict-JSON insight object
with a ``summary`` string and exactly three ``bullets``. The model is instructed —
via a system prompt and the user prompt — to return JSON only. The response is
parsed with ``json.loads`` and its shape validated; on a parse or shape failure the
call is retried once, and if that also fails a safe default object is returned so
callers never have to handle an exception. The ``ANTHROPIC_API_KEY`` is read from
the environment (loaded from ``.env`` via python-dotenv), never hardcoded.
"""

from __future__ import annotations

import json
import logging
import os

import anthropic
from dotenv import load_dotenv

# Load environment variables from .env before reading ANTHROPIC_API_KEY.
load_dotenv()

logger = logging.getLogger(__name__)

# Sonnet 4.6: capable enough for a short summarisation task at low cost.
_MODEL = "claude-sonnet-4-6"

# A one-line summary plus three short bullets needs very little room; keep the
# ceiling small to bound cost.
_MAX_TOKENS = 200

# Instruct the model to emit raw JSON with no surrounding prose or code fences,
# so json.loads can parse the response text directly.
_SYSTEM = "Respond with JSON only. No prose, no code fences."


def _fallback() -> dict:
    """Return a fresh copy of the safe default insight object.

    Used when the model is unreachable or its output can't be parsed into the
    required shape. A new dict (with its own bullets list) is returned each call
    so callers can mutate the result without affecting later fallbacks.
    """
    return {
        "summary": "Insights are unavailable right now. Please try again later.",
        "bullets": [
            "Spending insights could not be generated.",
            "The analysis service is temporarily unavailable.",
            "Please try again later.",
        ],
    }


def _summarise(expenses: list[dict]) -> str:
    """Render the expenses into a compact one-line-per-expense text summary.

    Each line carries the base amount (INR minor units), category, and status —
    the three fields the model reasons over. Amounts are shown in whole rupees
    for readability; missing fields degrade to placeholders rather than raising.
    """
    lines: list[str] = []
    for expense in expenses:
        amount_base_minor = expense.get("amount_base_minor", 0) or 0
        category = expense.get("category", "uncategorised")
        status = expense.get("status", "unknown")
        lines.append(f"- INR {amount_base_minor / 100:.2f} | {category} | {status}")
    return "\n".join(lines)


def _parse_insight(text: str) -> dict:
    """Parse ``text`` as strict JSON and validate the required insight shape.

    Expects an object with a ``summary`` string and a ``bullets`` array of
    exactly three strings. Raises ``ValueError`` (which ``json.JSONDecodeError``
    subclasses) when the text is not JSON or does not match that shape, so the
    caller can uniformly catch both failure modes.
    """
    data = json.loads(text)
    if (
        isinstance(data, dict)
        and isinstance(data.get("summary"), str)
        and isinstance(data.get("bullets"), list)
        and len(data["bullets"]) == 3
        and all(isinstance(bullet, str) for bullet in data["bullets"])
    ):
        return {"summary": data["summary"], "bullets": list(data["bullets"])}
    raise ValueError("insight response did not match the required JSON shape")


def generate_insight(expenses: list[dict]) -> dict:
    """Return a strict-JSON insight object for the given expenses.

    The result is a dict with a ``summary`` string and a ``bullets`` list of
    exactly three strings. Builds a compact summary of
    ``amount_base_minor``/``category``/``status`` and asks the Anthropic Messages
    API for the insights as JSON. On an empty list, on any API or network error,
    or when the response can't be parsed into the required shape after one retry,
    a safe default object is returned instead of raising.
    """
    if not expenses:
        return {
            "summary": "No expenses to analyse yet.",
            "bullets": [
                "No expenses have been submitted.",
                "Submit an expense to see insights.",
                "There is nothing to analyse right now.",
            ],
        }

    summary = _summarise(expenses)
    prompt = (
        "Here is a list of expenses (base amount in INR, category, status):\n"
        f"{summary}\n\n"
        "Return a JSON object with exactly two keys:\n"
        '- "summary": a single-sentence string summarising the spending.\n'
        '- "bullets": an array of exactly three strings, each a short insight.\n'
        "Respond with JSON only — no prose, no code fences."
    )

    try:
        # Strip surrounding whitespace: an exported env var or a CRLF .env can
        # leave a trailing "\r" on the key, which is rejected as an illegal HTTP
        # header value. Fall through to the SDK's own resolution when unset.
        api_key = os.getenv("ANTHROPIC_API_KEY")
        client = anthropic.Anthropic(api_key=api_key.strip() if api_key else None)

        def _call() -> str:
            """Make one request and concatenate the response's text blocks."""
            response = client.messages.create(
                model=_MODEL,
                max_tokens=_MAX_TOKENS,
                system=_SYSTEM,
                messages=[{"role": "user", "content": prompt}],
            )
            return "".join(
                block.text for block in response.content if block.type == "text"
            )

        try:
            return _parse_insight(_call())
        except ValueError:
            # Malformed JSON or wrong shape — retry the call once before falling
            # back, in case the first response was a one-off formatting slip.
            logger.warning("Insight response was not valid JSON; retrying once.")
            try:
                return _parse_insight(_call())
            except ValueError:
                logger.exception("Insight response was not valid JSON after retry.")
                return _fallback()
    except (anthropic.APIError, anthropic.APIConnectionError) as exc:
        logger.exception("Anthropic insight generation failed: %s", exc)
        return _fallback()
    except Exception as exc:  # noqa: BLE001 — never let insight generation break a caller.
        logger.exception("Unexpected error generating insight: %s", exc)
        return _fallback()
