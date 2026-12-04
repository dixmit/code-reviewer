# OCA PR reviewer

Runs an OpenAI-compatible model as a tool-using agent that reviews a GitHub Pull Request
following [OCA_AGENT.md](OCA_AGENT.md) and the rules in [AGENTS.md](AGENTS.md).

The model gets a compact overview and pulls what it needs through **read-only tools**
(commits, per-commit and per-file diffs, repo files, existing threads, other PRs,
OCA code/module search, Odoo source per series, CI failures). It records findings with
`add_finding`, which rejects lines outside the diff, and ends with `finish`. Posting is
done by the program, never by the model: there is no approve/submit tool.

## Setup
```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt   # or: pip install -e .
export GITHUB_TOKEN=ghp_...       # needs PR read (and write for --post)
export OPENAI_API_KEY=sk-...
# optional: export OPENAI_BASE_URL=... OPENAI_MODEL=...
```

## Usage
```bash
oca-review https://github.com/OCA/<repo>/pull/<N>            # print review
oca-review <URL> --output review.json                        # also save JSON
oca-review <URL> --post                                      # create a PENDING draft review
oca-review <URL> --skills ./skills   # skills folder (default ~/.claude/skills, env OCA_REVIEW_SKILLS, --no-skills to disable)
oca-review <URL> --agent my_agent.md --verbose --max-turns 30  # custom prompt, show tool calls
oca-review <URL> --log urllib3:DEBUG,code_reviewer.agent:INFO,WARNING  # per-logger levels
```

Reviews are never submitted automatically; `--post` leaves them pending so you can
read and submit them in the GitHub UI. No tests or linters are run.
GitHub code search (`search_code`, `search_modules`) needs an authenticated `GITHUB_TOKEN`.
