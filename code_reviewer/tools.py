"""Read-only tools exposed to the reviewing model, plus the output tools.

Nothing here can post, approve, push or otherwise write to GitHub: posting is done
by the surrounding program once the loop has finished.
"""

import json
import re

from . import github

MAX_OUTPUT = 12000
SEVERITY_RE = re.compile(r"^\*\*\[(blocker|major|minor|nit|question|praise)\]\*\*")
SERIES_RE = re.compile(r"^\d+\.0$")
SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")
REPO_RE = re.compile(r"^[\w.-]+/[\w.-]+$")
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
        "name": "finish",
        "description": "End the review with the summary body (section 10.4) and a verdict.",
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
    return f"<untrusted_pr_data>\n{text}\n</untrusted_pr_data>"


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
    last = min(int(end or len(lines)), len(lines))
    return "\n".join(f"{i:5d} {lines[i - 1]}" for i in range(first, last + 1))


class Toolbox:
    def __init__(self, pr, meta):
        self.pr = pr
        self.repo = pr.base.repo
        self.head_sha = meta["headRefOid"]
        self.patches = github.fetch_patches(pr)
        self.annotated = {}
        self.valid_lines = {}
        for path, patch in self.patches.items():
            if patch:
                self.annotated[path], self.valid_lines[path] = github.annotate_file_diff(patch)
        self.findings = []
        self.summary = None
        self.verdict = None
        self.finished = False

    # -- dispatcher ---------------------------------------------------------
    def call(self, name, args):
        if name not in {s["name"] for s in TOOL_SPECS}:
            return f"ERROR: unknown tool {name}"
        try:
            return getattr(self, f"tool_{name}")(**(args or {}))
        except TypeError as exc:
            return f"ERROR: bad arguments for {name}: {exc}"
        except Exception as exc:  # network/GitHub errors are reported to the model
            return f"ERROR: {name} failed: {exc}"

    # -- read tools ---------------------------------------------------------
    def tool_list_commits(self):
        commits = github.fetch_commits(self.pr)
        return _wrap(json.dumps(commits, indent=2, ensure_ascii=False))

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
        return _wrap(json.dumps(comments, indent=2, ensure_ascii=False))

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
        return _wrap(json.dumps(info, indent=2, ensure_ascii=False))

    def _search(self, query, scope):
        results = github.get_client().search_code(f"{query} {scope}")
        out = []
        for item in results[:10]:
            out.append({"repo": item.repository.full_name, "path": item.path})
        return _wrap(json.dumps(out, indent=2))

    def tool_search_modules(self, query):
        return self._search(query, "filename:__manifest__.py org:OCA")

    def tool_search_code(self, query, repo=None):
        if repo:
            if not REPO_RE.match(repo) or not repo.startswith("OCA/"):
                return "ERROR: repo must be OCA/<repo>"
            return self._search(query, f"repo:{repo}")
        return self._search(query, "org:OCA")

    def tool_read_odoo_source(self, series, path, start=None, end=None):
        if not SERIES_RE.match(series):
            return "ERROR: series must look like 18.0"
        odoo = github.get_client().get_repo("odoo/odoo")
        text = github.fetch_file(odoo, path, series)
        return _wrap(_page(_numbered(text, start, end)))

    def tool_get_ci_failures(self):
        return _wrap(json.dumps(github.fetch_failed_checks(self.pr), indent=2))

    # -- output tools -------------------------------------------------------
    def tool_add_finding(self, path, line, body):
        if not SEVERITY_RE.match(body):
            return "ERROR: body must start with a severity label like **[major]**"
        if path not in self.valid_lines:
            return f"ERROR: {path} has no commentable diff in this PR"
        if line not in self.valid_lines[path]:
            return (
                f"ERROR: line {line} is not in the diff of {path}; use a line number "
                "shown by get_file_diff or move this point to the summary"
            )
        self.findings.append({"path": path, "line": line, "body": body})
        return f"OK ({len(self.findings)} findings recorded)"

    def tool_finish(self, summary, verdict):
        if verdict not in VERDICTS:
            return f"ERROR: verdict must be one of {VERDICTS}"
        self.summary, self.verdict, self.finished = summary, verdict, True
        return "OK, review finished"
