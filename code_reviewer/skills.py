"""Skills: folders with a SKILL.md (frontmatter name/description + instructions) and
optional reference files. They are model independent: the model sees only an index
in the system prompt and pulls the content through `load_skill` / `read_skill_file`.
"""

import logging
import re
from pathlib import Path

_logger = logging.getLogger(__name__)

DEFAULT_SKILLS_DIR = Path("~/.claude/skills")
TEXT_SUFFIXES = {".md", ".txt", ".rst", ".csv", ".json", ".yml", ".yaml"}


def _frontmatter(text):
    """Return ({key: value}, body) for a SKILL.md with a simple YAML frontmatter."""
    match = re.match(r"^---\n(.*?)\n---\n?(.*)$", text, re.S)
    if not match:
        return {}, text
    meta, key = {}, None
    for line in match.group(1).splitlines():
        top = re.match(r"^([\w-]+):\s*(.*)$", line)
        if top and not line.startswith(" "):
            key, value = top.group(1), top.group(2).strip()
            meta[key] = "" if value in (">", ">-", "|", "|-") else value.strip("\"'")
        elif key and line.strip():
            meta[key] = f"{meta[key]} {line.strip()}".strip()
    return meta, match.group(2)


class Skills:
    def __init__(self, dirs):
        """`dirs`: skill folders, or parent folders containing skill folders."""
        self.skills = {}
        for directory in dirs:
            root = Path(directory).expanduser()
            if not root.is_dir():
                _logger.warning("Skills directory not found: %s", root)
                continue
            candidates = [root] if (root / "SKILL.md").is_file() else sorted(root.iterdir())
            for path in candidates:
                skill_file = path / "SKILL.md"
                if not skill_file.is_file():
                    continue
                meta, _ = _frontmatter(skill_file.read_text(encoding="utf-8"))
                name = meta.get("name") or path.name
                self.skills.setdefault(
                    name, {"path": path.resolve(), "description": meta.get("description", "")}
                )
        _logger.info("Skills available: %s", ", ".join(self.skills) or "none")

    def __bool__(self):
        return bool(self.skills)

    def index(self):
        """Text for the system prompt listing the skills."""
        lines = [
            "## Skills",
            "Skills are extra review guidelines. Their content is NOT loaded yet: call "
            "`load_skill(name)` when a skill's description matches what you are "
            "checking (e.g. security rules before the security round), and "
            "`read_skill_file(name, path)` for files it links to. Load only what you "
            "need; do not reload a skill you already read.",
        ]
        for name, skill in self.skills.items():
            lines.append(f"- `{name}`: {' '.join(skill['description'].split())}")
        return "\n".join(lines)

    def load(self, name):
        skill = self.skills.get(name)
        if not skill:
            return f"ERROR: unknown skill {name!r}; available: {sorted(self.skills)}"
        text = (skill["path"] / "SKILL.md").read_text(encoding="utf-8")
        _, body = _frontmatter(text)
        files = sorted(
            str(p.relative_to(skill["path"]))
            for p in skill["path"].rglob("*")
            if p.is_file() and p.name != "SKILL.md" and p.suffix in TEXT_SUFFIXES
        )
        if files:
            body += "\n\n[Files you can read with read_skill_file: " + ", ".join(files) + "]"
        return body

    def read_file(self, name, path):
        skill = self.skills.get(name)
        if not skill:
            return f"ERROR: unknown skill {name!r}; available: {sorted(self.skills)}"
        target = (skill["path"] / path).resolve()
        if not target.is_relative_to(skill["path"]) or not target.is_file():
            return f"ERROR: {path} is not a file of skill {name}"
        if target.suffix not in TEXT_SUFFIXES:
            return f"ERROR: {path} is not a text file"
        return target.read_text(encoding="utf-8")
