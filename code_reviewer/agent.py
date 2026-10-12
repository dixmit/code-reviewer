"""The review loop: the model calls tools until it calls `finish` or limits are hit."""

import json
import logging

from .llm import chat_with_tools
from .tools import TOOL_SPECS

_logger = logging.getLogger(__name__)

FORCE_FINISH = (
    "Turn or token budget reached. Call `finish` now with the summary of what you have "
    "found so far and list in 'Not verified' that the review is incomplete."
)


KEEP_RECENT = 6  # tool results kept in full; older big ones are replaced by a stub
STUB_MIN = 400  # results shorter than this are kept as they are
NEVER_STUB = {"add_finding", "finish"}


def compact_history(messages, keep=KEEP_RECENT):
    """Replace old, large tool results by a short stub (the model can call the tool again).

    Every turn resends the whole conversation, so stale diffs and file dumps are the
    main token cost of a long review.
    """
    names = {}
    for msg in messages:
        for call in msg.get("tool_calls") or []:
            names[call["id"]] = call["function"]["name"]
    tool_idx = [i for i, m in enumerate(messages) if m.get("role") == "tool"]
    for i in tool_idx[:-keep] if keep else tool_idx:
        msg = messages[i]
        name = names.get(msg.get("tool_call_id"), "tool")
        content = msg.get("content") or ""
        if name in NEVER_STUB or len(content) < STUB_MIN or content.startswith("[omitted"):
            continue
        msg["content"] = (
            f"[omitted: old {name} result ({len(content)} chars), call it again if needed]"
        )


def run(client, toolbox, messages, model=None, max_turns=40, max_tokens=400000):
    """Run the loop; results are stored in `toolbox` (findings, summary, verdict)."""
    used = 0
    for turn in range(max_turns):
        forced = used >= max_tokens
        if forced:
            messages.append({"role": "user", "content": FORCE_FINISH})
            specs = [s for s in TOOL_SPECS if s["name"] == "finish"]
        else:
            specs = TOOL_SPECS
        compact_history(messages)
        msg, usage = chat_with_tools(client, messages, specs, model)
        used += usage.total_tokens if usage else 0
        messages.append(msg.model_dump(exclude_none=True))
        if not msg.tool_calls:
            messages.append({
                "role": "user",
                "content": "Continue using the tools, and call `finish` when done.",
            })
            continue
        for call in msg.tool_calls:
            try:
                args = json.loads(call.function.arguments or "{}")
            except json.JSONDecodeError:
                result = "ERROR: arguments are not valid JSON"
            else:
                _logger.debug("[%s] %s %s", turn, call.function.name, args)
                result = toolbox.call(call.function.name, args)
            messages.append({"role": "tool", "tool_call_id": call.id, "content": result})
        if toolbox.finished:
            return
        if forced:
            break
    _force_finish(client, toolbox, messages, model)


def _force_finish(client, toolbox, messages, model):
    messages.append({"role": "user", "content": FORCE_FINISH})
    finish = [s for s in TOOL_SPECS if s["name"] == "finish"]
    msg, _ = chat_with_tools(
        client, messages, finish, model,
        tool_choice={"type": "function", "function": {"name": "finish"}},
    )
    for call in msg.tool_calls or []:
        try:
            args = json.loads(call.function.arguments or "{}")
        except json.JSONDecodeError:
            continue
        _logger.debug("[forced] %s", call.function.name)
        toolbox.call(call.function.name, args)
    if not toolbox.finished:
        toolbox.summary = (
            "Review incomplete: the agent did not finish within its limits.\n\n"
            f"Findings recorded so far: {len(toolbox.findings)}."
        )
        toolbox.verdict = "unsure"
