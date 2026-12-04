"""The review loop: the model calls tools until it calls `finish` or limits are hit."""

import json
import logging

import openai

from .llm import chat_with_tools
from .tools import TOOL_SPECS

_logger = logging.getLogger(__name__)

FORCE_FINISH = (
    "Turn or token budget reached. Call `finish` now with the summary of what you have "
    "found so far and list in 'Not verified' that the review is incomplete."
)


KEEP_RECENT = 12  # tool results kept in full; older big ones are replaced by a stub
STUB_MIN = 400  # results shorter than this are kept as they are
NEVER_STUB = {"add_finding", "finish"}
# Verified API facts are needed in every round: keep grep-sized odoo source results.
STUB_MIN_BY_TOOL = {"read_odoo_source": 4000}


def compact_history(messages, keep=KEEP_RECENT):
    """Replace old, large tool results by a short stub (the model can call the tool again).

    Every turn resends the whole conversation, so stale diffs and file dumps are the
    main token cost of a long review.
    """
    names = {}
    for msg in messages:
        for call in msg.get("tool_calls") or []:
            fn = call["function"]
            names[call["id"]] = f"{fn['name']} {fn.get('arguments') or ''}".strip()
    tool_idx = [i for i, m in enumerate(messages) if m.get("role") == "tool"]
    for i in tool_idx[:-keep] if keep else tool_idx:
        msg = messages[i]
        name = names.get(msg.get("tool_call_id"), "tool")
        content = msg.get("content") or ""
        tool = name.split(" ", 1)[0]
        if (
            tool in NEVER_STUB
            or len(content) < STUB_MIN_BY_TOOL.get(tool, STUB_MIN)
            or content.startswith("[omitted")
        ):
            continue
        msg["content"] = (
            f"[omitted: {name} was already read and reviewed ({len(content)} chars). "
            "Do NOT call it again unless you need a specific range you have not seen; "
            "rely on your notes and the findings already recorded]"
        )


ROUNDS = (
    (
        "Relevance and PR hygiene",
        "Does this PR make sense at all? For [ADD] PRs use `search_modules` to check "
        "whether an OCA module already does the same. Check that the description matches "
        "the changes, the title/commit conventions, that the PR is focused, and the CI "
        "status (`get_ci_failures`). Read the diffs only as far as needed for this.",
    ),
    (
        "Security and access rights",
        "Apply the security checklist (AGENTS.md section 6) to every changed file, plus "
        "anything that would crash or break the install/upgrade.",
    ),
    (
        "Correctness, migrations and compatibility",
        "Check wrong behaviour, migration scripts and series compatibility (sections 9 "
        "and 5.3 on computes/overrides), performance (section 7) and missing or weak "
        "tests (section 8).",
    ),
    (
        "Polish",
        "Code style, naming, manifest, readme fragments, translations and other "
        "[minor]/[nit] points (sections 5.2-5.5). Be brief; skip what CI enforces.",
    ),
)

ROUND_INTRO = (
    "Review in rounds. Round {n} of {total}: {name}. Focus ONLY on this topic: later "
    "rounds cover the rest. {instructions} Findings already recorded stay recorded; "
    "do not repeat them. Record new ones with `add_finding`, then call `end_round`. "
    "A round with a [blocker] or [major] finding stops the review early."
)
ROUND_STOP = (
    "Review stopped after round {n} ({name}) because it found blocking issues. Call "
    "`finish` with the summary; under 'Not verified' say that rounds {skipped} were "
    "skipped. The verdict is needs_changes."
)
ROUND_DONE = "All rounds are complete. Call `finish` with the summary and verdict."
BLOCKING = ("**[blocker]**", "**[major]**")


def run(client, toolbox, messages, *args, **kwargs):
    """Run the review; an API failure (rate limit, context too long...) ends it as
    `unsure` but keeps the findings recorded so far so they can still be posted."""
    try:
        _run(client, toolbox, messages, *args, **kwargs)
    except openai.OpenAIError as exc:
        _logger.error("Review interrupted by an API error: %s", exc)
        if toolbox.finished:
            return
        toolbox.summary = (
            "### Review summary\n\n"
            "Review incomplete: the model API failed "
            f"({type(exc).__name__}: {str(exc)[:300]}).\n\n"
            f"Findings recorded so far: {len(toolbox.findings)}.\n\n"
            "**Not verified**\n- The rest of the review was not performed."
        )
        toolbox.verdict = "unsure"
        toolbox.finished = True


def _run(client, toolbox, messages, model=None, max_turns=40, max_tokens=400000,
         rounds=ROUNDS, stop_on_blocking=True):
    """Run the loop; results are stored in `toolbox` (findings, summary, verdict).

    With `rounds`, the review is split in ordered topics in the same conversation and
    stops after the first round that records a blocker/major finding, so the cheap
    and important checks come first. `rounds=None` is a single pass.
    `stop_on_blocking=False` runs every round regardless (useful for testing).
    """
    if not rounds:
        _loop(client, toolbox, messages, model, max_turns, max_tokens)
        if not toolbox.finished:
            _force_finish(client, toolbox, messages, model, FORCE_FINISH)
        return
    used = turns = 0
    specs = [s for s in toolbox.specs() if s["name"] != "finish"]
    final = ROUND_DONE
    for n, (name, instructions) in enumerate(rounds, 1):
        toolbox.round_done = False
        before = len(toolbox.findings)
        messages.append({
            "role": "user",
            "content": ROUND_INTRO.format(
                n=n, total=len(rounds), name=name, instructions=instructions
            ),
        })
        used, turns = _loop(
            client, toolbox, messages, model, max_turns, max_tokens, used, turns, specs
        )
        if toolbox.finished:
            return
        if not toolbox.round_done:  # budget exhausted
            final = FORCE_FINISH
            break
        new = toolbox.findings[before:]
        if stop_on_blocking and n < len(rounds) and any(f["body"].startswith(BLOCKING) for f in new):
            skipped = ", ".join(str(i) for i in range(n + 1, len(rounds) + 1))
            final = ROUND_STOP.format(n=n, name=name, skipped=skipped)
            break
    _force_finish(client, toolbox, messages, model, final)


def _loop(client, toolbox, messages, model, max_turns, max_tokens, used=0, turns=0,
          specs=None):
    """Call the model until `finish` / `end_round` or until the budget runs out."""
    done = "end_round" if specs else "finish"
    specs = specs or toolbox.specs()
    while turns < max_turns and used < max_tokens:
        compact_history(messages)
        msg, usage = chat_with_tools(client, messages, specs, model)
        turns += 1
        used += usage.total_tokens if usage else 0
        messages.append(msg.model_dump(exclude_none=True))
        if not msg.tool_calls:
            messages.append({
                "role": "user",
                "content": f"Continue using the tools, and call `{done}` when done.",
            })
            continue
        for call in msg.tool_calls:
            try:
                args = json.loads(call.function.arguments or "{}")
            except json.JSONDecodeError:
                result = "ERROR: arguments are not valid JSON"
            else:
                _logger.debug("[%s] %s %s", turns, call.function.name, args)
                result = toolbox.call(call.function.name, args)
            messages.append({"role": "tool", "tool_call_id": call.id, "content": result})
        if toolbox.finished or toolbox.round_done:
            break
    return used, turns


def _force_finish(client, toolbox, messages, model, instruction):
    messages.append({"role": "user", "content": instruction})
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
