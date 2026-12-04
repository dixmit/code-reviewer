from code_reviewer.skills import Skills
from code_reviewer.tools import Toolbox
from tests.test_tools import make_toolbox


def make_skill(root, name="demo"):
    d = root / name
    (d / "guidelines").mkdir(parents=True)
    (d / "SKILL.md").write_text(
        "---\nname: demo\ndescription: >-\n  Demo skill\n  on two lines.\n---\nBody\n"
    )
    (d / "guidelines" / "a.md").write_text("rules")
    (root / "secret.md").write_text("nope")
    return d


def test_index_load_and_read(tmp_path):
    make_skill(tmp_path)
    skills = Skills([tmp_path])  # parent folder
    assert "`demo`: Demo skill on two lines." in skills.index()
    assert "Body" in skills.load("demo") and "guidelines/a.md" in skills.load("demo")
    assert skills.read_file("demo", "guidelines/a.md") == "rules"
    assert skills.read_file("demo", "../secret.md").startswith("ERROR")
    assert skills.load("nope").startswith("ERROR")


def test_single_skill_dir_and_tools(tmp_path):
    d = make_skill(tmp_path)
    tb = make_toolbox()
    names = {s["name"] for s in tb.specs()}
    assert "load_skill" not in names
    assert tb.call("load_skill", {"name": "demo"}).startswith("ERROR")
    tb.skills = Skills([d])
    assert "load_skill" in {s["name"] for s in tb.specs()}
    assert "Body" in tb.call("load_skill", {"name": "demo"})
