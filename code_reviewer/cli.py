"""Command line entry point: oca-review <PR_URL>."""

import argparse
import json
import logging
import sys
from collections import Counter

from github import GithubException

from . import github
from .agent import ROUNDS, run
from .llm import get_client
from .poster import post_pending_review
from .prompt import build_messages
from .tools import SEVERITY_RE, Toolbox
from dotenv import load_dotenv

load_dotenv()

_logger = logging.getLogger(__name__)


def validate_comments(comments, valid_lines):
    """Keep only comments anchored on a diff line; return (kept, rejected)."""
    kept, rejected = [], []
    for c in comments:
        path, line, body = c.get("path"), c.get("line"), c.get("body", "")
        if not SEVERITY_RE.match(body):
            body = f"**[question]** {body}"
        if isinstance(line, int) and line in valid_lines.get(path, set()):
            kept.append({"path": path, "line": line, "body": body})
        else:
            rejected.append({"path": path, "line": line, "body": body})
    return kept, rejected


def main(argv=None):
    parser = argparse.ArgumentParser(description="Review an OCA PR with an LLM agent")
    parser.add_argument("url", help="https://github.com/OWNER/REPO/pull/N")
    parser.add_argument("--model", help="override OPENAI_MODEL")
    parser.add_argument("--agent", help="agent prompt file (default: OCA_AGENT.md)")
    parser.add_argument("--max-turns", type=int, default=40,
                        help="max model turns before forcing a final answer")
    parser.add_argument("--max-tokens", type=int, default=400000,
                        help="token budget before forcing a final answer")
    parser.add_argument("--single-pass", action="store_true",
                        help="review everything in one pass instead of ordered rounds "
                        "that stop at the first round with blocker/major findings")
    parser.add_argument("--verbose", action="store_true",
                        help="log every tool call (debug level) to stderr")
    parser.add_argument("--post", action="store_true",
                        help="create a PENDING (draft) review on GitHub")
    parser.add_argument("--output", help="save the review as JSON to this file")
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )

    try:
        ref = github.parse_pr_url(args.url)
        _logger.info("Fetching %s#%s ...", ref.slug, ref.number)
        pr = github.get_pull(ref)
        meta = github.fetch_metadata(pr)
        toolbox = Toolbox(pr, meta)
        existing = github.fetch_existing_comments(pr)
        messages = build_messages(
            meta, len(existing), toolbox.file_stats, args.agent, toolbox.skipped
        )
        _logger.info("Running the review agent ...")
        run(get_client(), toolbox, messages, args.model, args.max_turns,
            args.max_tokens,
            rounds=None if args.single_pass else ROUNDS)
    except (ValueError, RuntimeError, OSError, GithubException) as exc:
        sys.exit(str(exc))

    # Safety net: add_finding already validates, but never post an unchecked comment.
    kept, rejected = validate_comments(toolbox.findings, toolbox.valid_lines)
    body = toolbox.summary or ""
    if rejected:
        body += "\n\n**Comments not attachable to a diff line**\n" + "\n".join(
            f"- `{c['path']}:{c['line']}` {c['body']}" for c in rejected
        )

    counts = Counter(SEVERITY_RE.match(c["body"]).group(1) for c in kept + rejected)
    _logger.info("Verdict: %s", toolbox.verdict or "unsure")
    _logger.info("Summary:\n%s", body)
    for c in kept:
        _logger.info("--- %s:%s\n%s", c["path"], c["line"], c["body"])
    _logger.info(
        "Findings: %s", ", ".join(f"{k}={v}" for k, v in counts.items()) or "none"
    )

    if args.output:
        with open(args.output, "w", encoding="utf-8") as fh:
            json.dump({"body": body, "comments": kept, "verdict": toolbox.verdict},
                      fh, indent=2)

    if args.post:
        try:
            url = post_pending_review(pr, meta["headRefOid"], body, kept)
        except (RuntimeError, GithubException) as exc:
            sys.exit(str(exc))
        _logger.info("PENDING review created (not submitted): %s", url)


if __name__ == "__main__":
    main()
