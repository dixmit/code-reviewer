"""Call an OpenAI-compatible chat completion endpoint with tool calling."""

import os

from openai import OpenAI


def get_client():
    return OpenAI(
        api_key=os.environ.get("OPENAI_API_KEY"),
        base_url=os.environ.get("OPENAI_BASE_URL") or None,
    )


def chat_with_tools(client, messages, tool_specs, model=None, tool_choice="auto"):
    """Return the assistant message (may contain tool_calls)."""
    response = client.chat.completions.create(
        model=model or os.environ.get("OPENAI_MODEL", "gpt-4o"),
        messages=messages,
        tools=[{"type": "function", "function": spec} for spec in tool_specs],
        tool_choice=tool_choice,
        temperature=0.2,
    )
    return response.choices[0].message, response.usage
