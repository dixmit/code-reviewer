from types import SimpleNamespace

from code_reviewer.github import annotate_file_diff
from code_reviewer.tools import Toolbox

PATCH = "@@ -1,2 +1,3 @@\n a\n+b\n c"


def make_toolbox():
    tb = Toolbox.__new__(Toolbox)
    tb.patches = {"m/a.py": PATCH, "img.png": None}
    tb.annotated, valid = annotate_file_diff(PATCH)
    tb.annotated = {"m/a.py": tb.annotated}
    tb.valid_lines = {"m/a.py": valid}
    tb.findings, tb.summary, tb.verdict, tb.finished = [], None, None, False
    return tb


def test_annotate_lines():
    _, valid = annotate_file_diff(PATCH)
    assert valid == {1, 2, 3}


def test_add_finding_validates_line_and_severity():
    tb = make_toolbox()
    assert tb.call("add_finding", {"path": "m/a.py", "line": 99, "body": "**[minor]** x"}).startswith("ERROR")
    assert tb.call("add_finding", {"path": "m/a.py", "line": 2, "body": "no label"}).startswith("ERROR")
    assert tb.call("add_finding", {"path": "nope.py", "line": 2, "body": "**[nit]** x"}).startswith("ERROR")
    assert tb.call("add_finding", {"path": "m/a.py", "line": 2, "body": "**[nit]** x"}).startswith("OK")
    assert len(tb.findings) == 1


def test_dispatcher_errors():
    tb = make_toolbox()
    assert tb.call("rm_rf", {}).startswith("ERROR: unknown tool")
    assert tb.call("get_file_diff", {"bad": 1}).startswith("ERROR: bad arguments")
    assert tb.call("get_file_diff", {"path": "zzz"}).startswith("ERROR")
    assert tb.call("get_commit_diff", {"sha": "../x"}).startswith("ERROR")
    assert tb.call("read_odoo_source", {"series": "../../x", "path": "a"}).startswith("ERROR")


def test_finish_and_no_write_tools():
    tb = make_toolbox()
    assert tb.call("finish", {"summary": "s", "verdict": "bogus"}).startswith("ERROR")
    assert tb.call("finish", {"summary": "s", "verdict": "correct"}).startswith("OK")
    assert tb.finished
    from code_reviewer.tools import TOOL_SPECS
    names = {s["name"] for s in TOOL_SPECS}
    assert not names & {"post_review", "approve", "submit_review", "push"}
