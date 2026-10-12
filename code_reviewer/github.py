"""Read-only access to a pull request through PyGithub."""

import os
import re
from dataclasses import dataclass

from github import Auth, Github

PR_URL_RE = re.compile(
    r"^https?://github\.com/(?P<owner>[\w.-]+)/(?P<repo>[\w.-]+)/pull/(?P<number>\d+)"
)
HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


@dataclass
class PRRef:
    owner: str
    repo: str
    number: int

    @property
    def slug(self):
        return f"{self.owner}/{self.repo}"


def parse_pr_url(url):
    match = PR_URL_RE.match(url.strip())
    if not match:
        raise ValueError(f"Not a valid GitHub PR URL: {url}")
    return PRRef(match["owner"], match["repo"], int(match["number"]))


_client = None


def get_client():
    global _client
    if _client is None:
        token = os.environ.get("GITHUB_TOKEN")
        if not token:
            raise RuntimeError("GITHUB_TOKEN is not set")
        _client = Github(auth=Auth.Token(token))
    return _client


def get_pull(ref):
    """Return the PyGithub PullRequest object for `ref`."""
    return get_client().get_repo(ref.slug).get_pull(ref.number)


def fetch_commits(pr):
    return [
        {"sha": c.sha, "message": c.commit.message, "author": c.commit.author.name}
        for c in pr.get_commits()
    ]


def fetch_commit_patches(repo, sha):
    """Return {path: patch} for a single commit."""
    return {f.filename: f.patch for f in repo.get_commit(sha).files}


def fetch_file(repo, path, ref):
    """Return the decoded text of `path` at `ref` (a sha or branch)."""
    content = repo.get_contents(path, ref=ref)
    if isinstance(content, list):
        return "\n".join(c.path for c in content)
    return content.decoded_content.decode("utf-8", errors="replace")


def fetch_failed_checks(pr):
    out = []
    for run in pr.base.repo.get_commit(pr.head.sha).get_check_runs():
        if run.conclusion in ("failure", "timed_out", "cancelled"):
            output = run.output
            out.append({
                "name": run.name,
                "conclusion": run.conclusion,
                "title": output.title if output else None,
                "summary": (output.summary or "")[:2000] if output else None,
                "url": run.html_url,
            })
    return out


def fetch_metadata(pr):
    head_sha = pr.head.sha
    checks = [
        {"name": run.name, "conclusion": run.conclusion or run.status}
        for run in pr.base.repo.get_commit(head_sha).get_check_runs()
    ]
    return {
        "title": pr.title,
        "body": pr.body,
        "baseRefName": pr.base.ref,
        "headRefOid": head_sha,
        "author": {"login": pr.user.login if pr.user else None},
        "labels": [{"name": label.name} for label in pr.labels],
        "commits": [
            {"messageHeadline": c.commit.message.splitlines()[0]}
            for c in pr.get_commits()
        ],
        "files": [{"path": f.filename} for f in pr.get_files()],
        "statusCheckRollup": checks,
    }


def fetch_patches(pr):
    """Return {path: patch}; patch is None for binary or very large files."""
    return {f.filename: f.patch for f in pr.get_files()}


def fetch_existing_comments(pr):
    return [
        {"path": c.path, "line": c.line, "body": c.body}
        for c in pr.get_review_comments()
    ]


def annotate_file_diff(text):
    """Prefix added/context lines with their new-file line number.

    Returns (annotated_text, set_of_commentable_new_line_numbers).
    """
    out = []
    valid = set()
    new_line = None
    for line in text.splitlines():
        hunk = HUNK_RE.match(line)
        if hunk:
            new_line = int(hunk.group(1))
            out.append(line)
        elif new_line is None:
            out.append(line)
        elif line.startswith("-"):
            out.append(f"     {line}")
        elif line.startswith("\\"):
            out.append(line)
        else:
            valid.add(new_line)
            out.append(f"{new_line:5d} {line}")
            new_line += 1
    return "\n".join(out), valid
