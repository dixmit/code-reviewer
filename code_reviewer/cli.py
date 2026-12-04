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
from .skills import DEFAULT_SKILLS_DIR, Skills
from .tools import SEVERITY_RE, Toolbox
from dotenv import load_dotenv
import os

load_dotenv()

_logger = logging.getLogger(__name__)


class ColorFormatter(logging.Formatter):
    RESET = "\033[0m"
    DIM = "\033[2m"
    LEVEL_COLORS = {
        logging.DEBUG: "\033[36m",           # cyan
        logging.INFO: "\033[32m",            # green
        logging.WARNING: "\033[33m",         # yellow
        logging.ERROR: "\033[31m",           # red
        logging.CRITICAL: "\033[1;97;41m",   # bold white on red
    }

    def __init__(self, use_color: bool = True):
        super().__init__(datefmt="%Y-%m-%d %H:%M:%S")
        self.use_color = use_color

    def format(self, record: logging.LogRecord) -> str:
        ts = self.formatTime(record, self.datefmt)
        level = f"{record.levelname:<8}"
        msg = record.getMessage()

        if self.use_color:
            color = self.LEVEL_COLORS.get(record.levelno, "")
            line = (
                f"{self.DIM}{ts}{self.RESET} "
                f"{color}{level}{self.RESET} "
                f"{self.DIM}{record.name}{self.RESET}: {msg}"
            )
        else:
            line = f"{ts} {level} {record.name}: {msg}"

        if record.exc_info:
            line += "\n" + self.formatException(record.exc_info)
        return line

def parse_log_spec(spec: str) -> dict:
    """Parse "urllib3:DEBUG,code_reviewer.agent:INFO,WARNING" into {logger: level}.

    A bare level applies to the root logger ("" key).
    """
    levels = {}
    for item in filter(None, (i.strip() for i in (spec or "").split(","))):
        name, _, level = item.rpartition(":")
        level = level.strip().upper()
        if not isinstance(logging.getLevelName(level), int):
            raise ValueError(f"invalid log level in {item!r}")
        levels[name.strip()] = logging.getLevelName(level)
    return levels


def setup_logging(verbose: bool = False, spec: str = "") -> None:
    use_color = sys.stderr.isatty() and "NO_COLOR" not in os.environ
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(ColorFormatter(use_color))
    logging.basicConfig(level=logging.INFO, handlers=[handler])
    if verbose:
        logging.getLogger("code_reviewer").setLevel(logging.DEBUG)
    for name, level in parse_log_spec(spec).items():
        logging.getLogger(name).setLevel(level)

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


def skill_dirs(cli_dirs):
    if cli_dirs:
        return cli_dirs
    env = os.environ.get("OCA_REVIEW_SKILLS")
    return env.split(os.pathsep) if env else [DEFAULT_SKILLS_DIR]


def main(argv=None):
    parser = argparse.ArgumentParser(description="Review an OCA PR with an LLM agent")
    parser.add_argument("url", help="https://github.com/OWNER/REPO/pull/N")
    parser.add_argument("--model", help="override OPENAI_MODEL")
    parser.add_argument("--agent", help="agent prompt file (default: OCA_AGENT.md)")
    parser.add_argument("--skills", action="append", metavar="DIR",
                        help="skills folder (a skill, or a folder of skills); "
                        "repeatable. Default: env OCA_REVIEW_SKILLS (os.pathsep "
                        f"separated) or {DEFAULT_SKILLS_DIR}")
    parser.add_argument("--no-skills", action="store_true",
                        help="do not offer any skill to the model")
    parser.add_argument("--max-turns", type=int, default=40,
                        help="max model turns before forcing a final answer")
    parser.add_argument("--max-tokens", type=int, default=400000,
                        help="token budget before forcing a final answer")
    parser.add_argument("--single-pass", action="store_true",
                        help="review everything in one pass instead of ordered rounds "
                        "that stop at the first round with blocker/major findings")
    parser.add_argument("--all-rounds", action="store_true",
                        help="run every round even after a blocker/major finding "
                        "(for testing)")
    parser.add_argument("--verbose", action="store_true",
                        help="shortcut for --log code_reviewer:DEBUG (log every tool call)")
    parser.add_argument("--log", default=os.environ.get("OCA_REVIEW_LOG", ""),
                        metavar="SPEC",
                        help="comma-separated logger:LEVEL pairs, e.g. "
                        "'urllib3:DEBUG,code_reviewer.agent:INFO,WARNING'; a bare "
                        "level sets the root logger. Default: env OCA_REVIEW_LOG")
    parser.add_argument("--post", action="store_true",
                        help="create a PENDING (draft) review on GitHub")
    parser.add_argument("--output", help="save the review as JSON to this file")
    args = parser.parse_args(argv)
    try:
        setup_logging(args.verbose, args.log)
    except ValueError as exc:
        parser.error(f"--log: {exc}")

    try:
        ref = github.parse_pr_url(args.url)
        _logger.info("Fetching %s#%s ...", ref.slug, ref.number)
        pr = github.get_pull(ref)
        meta = github.fetch_metadata(pr)
        skills = None if args.no_skills else Skills(skill_dirs(args.skills))
        toolbox = Toolbox(pr, meta, skills)
        existing = github.fetch_existing_comments(pr)
        messages = build_messages(
            meta, len(existing), toolbox.file_stats, args.agent, toolbox.skipped,
            toolbox.skills
        )
        _logger.info("Running the review agent ...")
        run(get_client(), toolbox, messages, args.model, args.max_turns,
            args.max_tokens,
            rounds=None if args.single_pass else ROUNDS,
            stop_on_blocking=not args.all_rounds)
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
