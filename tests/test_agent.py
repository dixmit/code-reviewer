import json
from types import SimpleNamespace

from code_reviewer import agent
from code_reviewer.github import annotate_file_diff
from code_reviewer.tools import Toolbox

PATCH = "@@ -1,2 +1,3 @@\n a\n+b\n c"
ROUNDS = (("one", "i1"), ("two", "i2"), ("three", "i3"))


def make_toolbox():
    tb = Toolbox.__new__(Toolbox)
    _, valid = annotate_file_diff(PATCH)
    tb.valid_lines = {"m/a.py": valid}
    tb.findings, tb.summary, tb.verdict = [], None, None
    tb.finished = tb.round_done = False
    return tb


class Msg:
    def __init__(self, calls):
        self.tool_calls = [
            SimpleNamespace(
                id=f"c{i}",
                function=SimpleNamespace(name=name, arguments=json.dumps(args)),
            )
            for i, (name, args) in enumerate(calls)
        ]

    def model_dump(self, exclude_none=True):
        return {"role": "assistant", "tool_calls": [
            {"id": c.id, "function": {"name": c.function.name}} for c in self.tool_calls
        ]}


def script(monkeypatch, steps):
    """Each model turn returns the next scripted list of tool calls."""
    steps = iter(steps)
    seen = []

    def fake(client, messages, specs, model=None, tool_choice="auto"):
        seen.append([s["name"] for s in specs])
        return Msg(next(steps)), SimpleNamespace(total_tokens=10)

    monkeypatch.setattr(agent, "chat_with_tools", fake)
    return seen


def finding(sev):
    return ("add_finding", {"path": "m/a.py", "line": 2, "body": f"**[{sev}]** x"})


FINISH = ("finish", {"summary": "s", "verdict": "needs_changes"})
END = ("end_round", {})


def test_stops_after_round_with_major(monkeypatch):
    seen = script(monkeypatch, [[finding("major")], [END], [FINISH]])
    tb, msgs = make_toolbox(), []
    agent.run(None, tb, msgs, rounds=ROUNDS)
    assert tb.finished and len(tb.findings) == 1
    assert "finish" not in seen[0] and seen[-1] == ["finish"]
    assert any("rounds 2, 3 were skipped" in m.get("content", "") for m in msgs)


def test_runs_all_rounds_with_only_minor(monkeypatch):
    script(monkeypatch, [[finding("minor")], [END], [END], [END], [FINISH]])
    tb, msgs = make_toolbox(), []
    agent.run(None, tb, msgs, rounds=ROUNDS)
    assert tb.finished
    assert sum("Review in rounds" in m.get("content", "") for m in msgs) == 3


def test_budget_exhausted_forces_finish(monkeypatch):
    script(monkeypatch, [[finding("minor")], [FINISH]])
    tb, msgs = make_toolbox(), []
    agent.run(None, tb, msgs, max_tokens=10, rounds=ROUNDS)
    assert tb.finished
    assert any(m.get("content") == agent.FORCE_FINISH for m in msgs)


def test_single_pass(monkeypatch):
    seen = script(monkeypatch, [[finding("minor")], [FINISH]])
    tb = make_toolbox()
    agent.run(None, tb, [], rounds=None)
    assert tb.finished and "finish" in seen[0]
