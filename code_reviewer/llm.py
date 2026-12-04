"""Call an OpenAI-compatible chat completion endpoint with tool calling."""

import logging
import os
import random
import time

import openai
from openai import OpenAI

_logger = logging.getLogger(__name__)

MAX_RETRIES = int(os.environ.get("OCA_REVIEW_MAX_RETRIES", "6"))
MAX_WAIT = 90  # seconds, upper bound of a single wait


def get_client():
    return OpenAI(
        api_key=os.environ.get("OPENAI_API_KEY"),
        base_url=os.environ.get("OPENAI_BASE_URL") or None,
    )


def _retry_after(exc):
    """Seconds asked by the server (Retry-After header), or None."""
    headers = getattr(getattr(exc, "response", None), "headers", None) or {}
    try:
        return float(headers.get("retry-after"))
    except (TypeError, ValueError):
        return None


def chat_with_tools(client, messages, tool_specs, model=None, tool_choice="auto"):
    """Return the assistant message (may contain tool_calls)."""
    kwargs = dict(
        model=model or os.environ.get("OPENAI_MODEL", "gpt-4o"),
        messages=messages,
        tools=[{"type": "function", "function": spec} for spec in tool_specs],
        tool_choice=tool_choice,
        temperature=0.2,
    )
    # The SDK already retries quickly; on top of that, wait longer for rate limits
    # (tokens-per-minute quotas need tens of seconds).
    for attempt in range(MAX_RETRIES + 1):
        try:
            response = client.chat.completions.create(**kwargs)
            break
        except openai.RateLimitError as exc:
            if attempt >= MAX_RETRIES:
                raise
            wait = min(MAX_WAIT, _retry_after(exc) or 2 ** (attempt + 2))
            wait += random.uniform(0, 2)
            _logger.warning("Rate limited, retrying in %.0fs (%d/%d)",
                            wait, attempt + 1, MAX_RETRIES)
            time.sleep(wait)
    return response.choices[0].message, response.usage
