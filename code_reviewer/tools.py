"""Read-only tools exposed to the reviewing model, plus the output tools.

Nothing here can post, approve, push or otherwise write to GitHub: posting is done
by the surrounding program once the loop has finished.
"""

import json
import logging
import re
import time

from . import github

_logger = logging.getLogger(__name__)

MAX_OUTPUT = 12000
DEFAULT_WINDOW = 200  # lines returned by read_file/read_odoo_source without start/end
GENERATED_RE = re.compile(
    r"(\.pots?$|(^|/)i18n/.*\.po$|(^|/)README\.rst$|"
    r"(^|/)static/description/index\.html$)"
)
SEVERITY_RE = re.compile(r"^\*\*\[(blocker|major|minor|nit|question|praise)\]\*\*")
SERIES_RE = re.compile(r"^\d+\.0$")
SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")
REPO_RE = re.compile(r"^[\w.-]+/[\w.-]+$")
CACHED_TOOLS = {
    "load_skill", "read_skill_file",
    "get_file_diff", "read_file", "read_odoo_source", "get_commit_diff", "list_commits",
    "list_existing_comments", "get_ci_failures", "search_code", "search_modules",
}
VERDICTS = ("correct", "needs_changes", "unsure")

TOOL_SPECS = [
    {
        "name": "list_commits",
        "description": "List the commits of the PR (sha, author, full message), oldest first.",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "get_commit_diff",
        "description": (
            "Diff of ONE commit of the PR. Line numbers are those of the file at that "
            "commit: use get_file_diff to find the lines you can comment on."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "sha": {"type": "string"},
                "path": {"type": "string", "description": "optional: only this file"},
                "offset": {"type": "integer"},
            },
            "required": ["sha"],
        },
    },
    {
        "name": "get_file_diff",
        "description": (
            "Full PR diff of one file, annotated with new-file line numbers. Only lines "
            "with a number can receive comments."
        ),
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string"}, "offset": {"type": "integer"}},
            "required": ["path"],
        },
    },
    {
        "name": "read_file",
        "description": (
            "Read a file of the PR repository with line numbers (default: at the PR head)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "ref": {"type": "string", "description": "sha or branch; default PR head"},
                "start": {"type": "integer"},
                "end": {"type": "integer"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "list_existing_comments",
        "description": "Existing inline review comments on the PR, to avoid duplicates.",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "get_pull",
        "description": (
            "Metadata and file list of another PR (e.g. a 'depends on' PR). Only the PR "
            "owner's organisation and OCA are allowed."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "repo": {"type": "string", "description": "OWNER/REPO"},
                "number": {"type": "integer"},
            },
            "required": ["repo", "number"],
        },
    },
    {
        "name": "search_modules",
        "description": (
            "Search OCA for existing modules (by manifest) that already do what the PR "
            "adds. Returns repo/path of matching __manifest__.py files."
        ),
        "parameters": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
    },
    {
        "name": "search_code",
        "description": "Search code in the OCA organisation (or one OCA repo).",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "repo": {"type": "string", "description": "optional OCA/REPO"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "read_odoo_source",
        "description": (
            "Read a file from odoo/odoo for a given series (e.g. 18.0) to verify that an "
            "API exists, was removed or deprecated. Use it instead of relying on memory."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "series": {"type": "string"},
                "path": {"type": "string", "description": "e.g. odoo/models.py"},
                "start": {"type": "integer"},
                "end": {"type": "integer"},
                "grep": {
                    "type": "string",
                    "description": (
                        "optional regex: return only matching lines with `context` "
                        "lines around them (much cheaper than reading the file)"
                    ),
                },
                "context": {"type": "integer", "description": "default 3"},
            },
            "required": ["series", "path"],
        },
    },
    {
        "name": "get_ci_failures",
        "description": "Failed CI check runs of the PR head with their output summary.",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "load_skill",
        "description": (
            "Load the instructions of a skill listed in the system prompt. Only "
            "available when skills are configured."
        ),
        "parameters": {
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
        },
    },
    {
        "name": "read_skill_file",
        "description": "Read a file referenced by a skill (path relative to the skill).",
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "path": {"type": "string", "description": "e.g. guidelines/generic.md"},
                "offset": {"type": "integer"},
            },
            "required": ["name", "path"],
        },
    },
    {
        "name": "add_finding",
        "description": (
            "Record one inline review comment. `line` must be a new-file line number "
            "shown by get_file_diff. The body must start with a severity label such as "
            "**[major]**. Returns an error if the line is not in the PR diff."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "line": {"type": "integer"},
                "body": {"type": "string"},
            },
            "required": ["path", "line", "body"],
        },
    },
    {
        "name": "end_round",
        "description": (
            "Declare the current review round complete (only when the user message "
            "asked you to work in rounds). Findings must already be recorded."
        ),
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "finish",
        "description": "End the review with the summary body (section 10.3) and a verdict.",
        "parameters": {
            "type": "object",
            "properties": {
                "summary": {"type": "string"},
                "verdict": {"type": "string", "enum": list(VERDICTS)},
            },
            "required": ["summary", "verdict"],
        },
    },
]


def _wrap(text):
    # Neutralise the delimiter so third-party content cannot close the block early.
    text = text.replace("untrusted_pr_data", "untrusted-pr-data")
    return f"<untrusted_pr_data>\n{text}\n</untrusted_pr_data>"


def _dumps(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def _page(text, offset=0):
    offset = max(int(offset or 0), 0)
    chunk = text[offset:offset + MAX_OUTPUT]
    end = offset + len(chunk)
    if end < len(text):
        chunk += f"\n[... truncated, {len(text) - end} chars left: call again with offset={end}]"
    return chunk


def _numbered(text, start=None, end=None):
    lines = text.splitlines()
    first = max(int(start or 1), 1)
    last = min(int(end or first + DEFAULT_WINDOW - 1), len(lines))
    out = "\n".join(f"{i:5d} {lines[i - 1]}" for i in range(first, last + 1))
    if not end and last < len(lines):
        out += (
            f"\n[... {len(lines) - last} more lines: call again with start={last + 1}"
            " (and end) to continue]"
        )
    return out


def _grep(text, pattern, context=3):
    """Matching lines of `text` with `context` lines around, numbered."""
    try:
        regex = re.compile(pattern)
    except re.error as exc:
        return f"ERROR: invalid regex: {exc}"
    lines = text.splitlines()
    context = max(int(3 if context is None else context), 0)
    keep = set()
    for i, line in enumerate(lines):
        if regex.search(line):
            keep.update(range(max(i - context, 0), min(i + context + 1, len(lines))))
    if not keep:
        return "[no match]"
    out, prev = [], None
    for i in sorted(keep):
        if prev is not None and i != prev + 1:
            out.append("   ...")
        out.append(f"{i + 1:5d} {lines[i]}")
        prev = i
    return "\n".join(out)


def _stats(patch):
    if not patch:
        return "binary or too large"
    lines = patch.splitlines()
    added = sum(1 for l in lines if l.startswith("+") and not l.startswith("+++"))
    deleted = sum(1 for l in lines if l.startswith("-") and not l.startswith("---"))
    return f"+{added}/-{deleted}"


SKILL_TOOLS = {"load_skill", "read_skill_file"}


class Toolbox:
    skills = None  # optional skills.Skills

    def __init__(self, pr, meta, skills=None):
        self.skills = skills or None
        self.pr = pr
        self.repo = pr.base.repo
        self.head_sha = meta["headRefOid"]
        all_patches = github.fetch_patches(pr)
        self.skipped = sorted(p for p in all_patches if GENERATED_RE.search(p))
        self.patches = {p: v for p, v in all_patches.items() if p not in self.skipped}
        self.file_stats = {p: _stats(v) for p, v in self.patches.items()}
        self.annotated = {}
        self.valid_lines = {}
        for path, patch in self.patches.items():
            if patch:
                self.annotated[path], self.valid_lines[path] = github.annotate_file_diff(patch)
        self.findings = []
        self.summary = None
        self.verdict = None
        self.finished = False
        self.round_done = False
        self.cache = {}
        self.repeats = {}

    # -- dispatcher ---------------------------------------------------------
    def specs(self):
        """Tool specs for this run (skill tools only when skills are configured)."""
        return [s for s in TOOL_SPECS if self.skills or s["name"] not in SKILL_TOOLS]

    def call(self, name, args):
        if name not in {s["name"] for s in self.specs()}:
            _logger.warning("Unknown tool requested: %s", name)
            return f"ERROR: unknown tool {name}"
        key = (name, json.dumps(args or {}, sort_keys=True))
        if name in CACHED_TOOLS and key in self.cache:
            self.repeats[key] = self.repeats.get(key, 0) + 1
            _logger.debug("%s: cache hit, call #%s with the same args", name,
                          self.repeats[key] + 1)
            if self.repeats[key] > 1:
                return (
                    f"ERROR: you already called {name} with these exact arguments "
                    f"{self.repeats[key]} times. Use the result you got before; for "
                    "read_odoo_source use `grep` with a precise regex instead."
                )
            return "[repeated call, same result as before]\n" + self.cache[key]
        started = time.monotonic()
        try:
            result = getattr(self, f"tool_{name}")(**(args or {}))
            if name in CACHED_TOOLS and not result.startswith("ERROR"):
                self.cache[key] = result
        except TypeError as exc:
            _logger.warning("%s: bad arguments: %s", name, exc)
            return f"ERROR: bad arguments for {name}: {exc}"
        except Exception as exc:  # network/GitHub errors are reported to the model
            _logger.warning("%s failed: %s", name, exc, exc_info=_logger.isEnabledFor(logging.DEBUG))
            return f"ERROR: {name} failed: {exc}"
        _logger.debug(
            "%s -> %s chars in %.2fs%s", name, len(result), time.monotonic() - started,
            f" ({result.splitlines()[0][:120]})" if result.startswith("ERROR") else "",
        )
        return result

    # -- read tools ---------------------------------------------------------
    def tool_list_commits(self):
        commits = github.fetch_commits(self.pr)
        return _wrap(_dumps(commits))

    def tool_get_commit_diff(self, sha, path=None, offset=0):
        if not SHA_RE.match(sha):
            return "ERROR: sha must be a hex commit id"
        patches = github.fetch_commit_patches(self.repo, sha)
        parts = []
        for file_path, patch in patches.items():
            if path and file_path != path:
                continue
            if not patch:
                parts.append(f"=== {file_path}\n[no diff: binary or too large]")
                continue
            annotated, _ = github.annotate_file_diff(patch)
            parts.append(f"=== {file_path}\n{annotated}")
        return _wrap(_page("\n".join(parts) or "[no matching files]", offset))

    def tool_get_file_diff(self, path, offset=0):
        if path in getattr(self, "skipped", ()):
            return "ERROR: generated file (pot/po/README.rst/index.html), not reviewed"
        if path not in self.patches:
            return "ERROR: file not changed by this PR"
        if path not in self.annotated:
            return "[no diff: binary or too large]"
        return _wrap(_page(self.annotated[path], offset))

    def tool_read_file(self, path, ref=None, start=None, end=None):
        text = github.fetch_file(self.repo, path, ref or self.head_sha)
        return _wrap(_page(_numbered(text, start, end)))

    def tool_list_existing_comments(self):
        comments = [
            {"path": c["path"], "line": c["line"], "body": c["body"][:500]}
            for c in github.fetch_existing_comments(self.pr)
        ]
        return _wrap(_dumps(comments))

    def tool_get_pull(self, repo, number):
        owner = repo.split("/")[0] if REPO_RE.match(repo) else None
        allowed = {"OCA", self.repo.owner.login}
        if owner not in allowed:
            return f"ERROR: only repositories of {sorted(allowed)} are allowed"
        other = github.get_client().get_repo(repo).get_pull(int(number))
        info = {
            "title": other.title,
            "state": other.state,
            "merged": other.merged,
            "base": other.base.ref,
            "author": other.user.login if other.user else None,
            "body": (other.body or "")[:3000],
            "files": [f.filename for f in other.get_files()][:100],
        }
        return _wrap(_dumps(info))

    def _search(self, query, scope):
        results = github.get_client().search_code(f"{query} {scope}")
        out = []
        for item in results[:10]:
            out.append({"repo": item.repository.full_name, "path": item.path})
        return _dumps(out)

    def tool_search_modules(self, query):
        return self._search(query, "filename:__manifest__.py org:OCA")

    def tool_search_code(self, query, repo=None):
        if repo:
            if not REPO_RE.match(repo) or not repo.startswith("OCA/"):
                return "ERROR: repo must be OCA/<repo>"
            return self._search(query, f"repo:{repo}")
        return self._search(query, "org:OCA")

    def tool_read_odoo_source(self, series, path, start=None, end=None, grep=None,
                              context=3):
        if not SERIES_RE.match(series):
            return "ERROR: series must look like 18.0"
        odoo = github.get_client().get_repo("odoo/odoo")
        text = github.fetch_file(odoo, path, series)
        if grep:
            return _page(_grep(text, grep, context))
        return _page(_numbered(text, start, end))  # odoo/odoo is trusted: no wrapper

    def tool_get_ci_failures(self):
        return _wrap(_dumps(github.fetch_failed_checks(self.pr)))

    # -- skills (trusted local files, no wrapper) -----------------------------
    def tool_load_skill(self, name):
        return _page(self.skills.load(name))

    def tool_read_skill_file(self, name, path, offset=0):
        return _page(self.skills.read_file(name, path), offset)

    # -- output tools -------------------------------------------------------
    def tool_add_finding(self, path, line, body):
        if not SEVERITY_RE.match(body):
            _logger.error("Severity failed: %s:%s %s", path, line, body)
            return "ERROR: body must start with a severity label like **[major]**"
        if path not in self.valid_lines:
            _logger.error("Not valid lines were passed: %s:%s %s", path, line, body)
            return f"ERROR: {path} has no commentable diff in this PR"
        if line not in self.valid_lines[path]:
            _logger.error("Line is not in the diff: %s:%s %s", path, line, body)
            return (
                f"ERROR: line {line} is not in the diff of {path}; use a line number "
                "shown by get_file_diff or move this point to the summary"
            )
        _logger.debug("Adding finding %s:%s %s", path, line, body)
        self.findings.append({"path": path, "line": line, "body": body})
        return f"OK ({len(self.findings)} findings recorded)"

    def tool_end_round(self):
        _logger.debug("Round ended with %s findings so far", len(self.findings))
        self.round_done = True
        return "OK, round ended"

    def tool_finish(self, summary, verdict):
        if verdict not in VERDICTS:
            return f"ERROR: verdict must be one of {VERDICTS}"
        _logger.debug("Finish: verdict=%s, %s findings", verdict, len(self.findings))
        self.summary, self.verdict, self.finished = summary, verdict, True
        return "OK, review finished"
