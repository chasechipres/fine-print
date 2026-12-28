# Contributing

Thanks for helping. This repo places orders (on paper today), so changes go through review, and anything that touches the
guardrails needs a test. Changes made with Claude follow the same rules (CLAUDE.md's "Changing this repo").

## Get set up

Follow [Setup](docs/setup.md#install), then type `/setup` in `claude`. You need your own private folder
(`fp init`) only to trade; the tests don't use it.

## What goes where

| Change | Where | Branch prefix |
|---|---|---|
| Code, the hook, tools | `fineprint/`, with tests in `tests/` | `feat/…` or `fix/…` |
| How Claude trades (the playbook) | `CLAUDE.md`, `.claude/` | `rules/…` |
| Docs | `README.md`, `docs/`, this file | `docs/…` |
| Defaults for new users | `templates/private/` | `feat/…` |
| **Your own** limits, notes, preferences | `private/` (your private repo, never a PR here) | - |

Nothing personal goes in this repo: no account values, positions, journal entries, private-repo links or
credentials. The pre-commit hook scans for secrets; don't skip it with `--no-verify`. No Claude or AI attribution either: no
Co-Authored-By trailers, session links or "Generated with/by" footers in commits, PR titles or PR descriptions.
The commit-msg hook refuses them locally, and the `pr-text` check refuses them on every PR, its commits included. The
footer that Claude's cloud sessions add to a PR description by themselves is removed by that check, so leave it alone.

## Repo layout

```
fine-print/                 shared (this repo)
├── CLAUDE.md               the playbook Claude follows; imports private/CLAUDE.md
├── CONTRIBUTING.md         how to change this repo
├── .mcp.json               Robinhood MCP server (URL only, no credentials)
├── .claude/                the agents, guardrail hooks, permission lists, the /setup and /trading-day skills
├── .githooks/              pre-commit: secret scan (both repos) + tests; commit-msg: no Claude or AI attribution
├── docs/                   strategy, setup, running it, guardrails and exits, the 24/7 cloud server
├── fineprint/
│   ├── __init__.py         the command line (`fp`)
│   ├── run.py              the day: goes through each run's steps and starts the agents with a time limit
│   ├── strategy.py         the strategy: the agents' answers, the settings, buying, stops and selling (paper only)
│   ├── outcomes.py         does it work: every stock followed, each agent against what it turned down
│   ├── news.py             SEC filings, Alpaca headlines and the press-release wires, by stock or market-wide
│   ├── reads.py            the read: the form a reader agent fills for a stock
│   ├── scan.py             merges a Robinhood scan's pages and says why names were skipped
│   ├── scanrank.py         ranks a scan by this morning's volume against a normal day
│   ├── market.py           prices, fundamentals and earnings dates (Yahoo)
│   ├── sessions.py         NYSE trading days, holidays and early closes
│   ├── exits.py            exit plans: the stop, how long to hold, the earnings date
│   ├── paper.py            the paper account: buys, sells, resting stops, splits, costs
│   ├── guardrails.py       order checks and the trading window
│   ├── hook.py             pre/post hooks on every Robinhood call
│   ├── dailyloss.py        daily loss stop, weekly loss stop (paper) and drawdown pause
│   ├── setupstop.py        stops a setup whose paper losses go past its limit
│   ├── graveyard.py        ideas rejected and retired, with the reason, so they aren't retested
│   ├── exam.py             a fixed test for the agents on saved documents, for before and after a change
│   ├── agents.py           starts an agent from code, with a time limit
│   ├── quant.py            is the paper record more than luck? five checks
│   ├── leveraged.py        leveraged and inverse funds, so a fund on a blocked stock is blocked too
│   ├── record.py           track record
│   ├── mine.py             the owner's own stocks, held or just sold, which the bot doesn't buy
│   ├── washlog.py          the bot's losing sales and their 30 days
│   ├── site.py             optional: closed paper trades to a website's ingest API, on `fp sync`
│   ├── lock.py             one machine at a time
│   ├── init.py             set up and sync private/
│   └── paths.py            where everything lives
├── templates/private/      what `fp init` copies into private/
├── tests/                  unit tests, plus doc facts vs the code
└── private/                YOUR private repo, ignored here
```

## Make the change

1. **Fork first** unless you've been added as a collaborator: only collaborators can push branches here.
   `gh repo fork chasechipres/fine-print --clone` makes your fork and clones it (or run `gh repo fork` in an
   existing clone; it adds your fork as `origin` and this repo as `upstream`). Keep `main` in sync with
   `gh repo sync <you>/fine-print` or `git pull upstream main`.
2. Branch off an up-to-date `main` (`git switch main && git pull --ff-only && git switch -c fix/…`). One topic
   per branch, pushed to your fork (collaborators can push to this repo). `main` is protected: no direct or
   force pushes, even for the owner.
3. Commit with a short imperative subject (≤ 72 chars, e.g. "Add stale-rules check to exit step 1") and a body
   only when the why isn't obvious.
4. Test: `uv run python -m unittest discover -s tests -t .`. The pre-commit hook runs the
   tests when code, templates, the docs (`README.md`, `docs/`, this file), `CLAUDE.md` or
   `.claude/settings.json` is staged, and `tests/test_readme.py` checks facts in the docs against the code, so a
   change that leaves them stale is refused. Fix the docs in the same commit.
   - **Hook or guardrails changes** (`fineprint/hook.py`, `guardrails.py`, `dailyloss.py`, `exits.py`, `paths.py`)
     need a test that covers them. Changes should fail closed: what the hook can't verify, it refuses.
   - **New limits** go in `templates/private/guardrails.toml` with a comment and a cautious value; `fp init`
     tells existing users to copy them in.

## Open the pull request

Title like a commit subject. Body, in this order:

- **Summary:** what changes and why, in 1-3 sentences.
- **Changes:** a bullet per file or behavior, naming the file.
- **Trading impact:** what this changes about orders, limits, exits or the runs, or "none". Every change is
  live at the next run after the merge, the agents' instructions included.
- **Testing:** the commands run and their result (e.g. "unittest: 149 passed"), plus anything checked by hand.

## Merging

Only the maintainer (and collaborators with write access) can merge. A PR is merged when:

- CI passes: GitHub Actions runs the tests on Linux and Windows for every PR, and `main` won't accept
  a merge until both pass,
- the branch is up to date with `main` (if `main` moved, click **Update branch** on the PR; CI runs again),
- the maintainer has reviewed it, and
- it's one topic with nothing personal in it.

It's merged with **squash**, so the PR title becomes the commit on `main`, and the branch is deleted afterward.
Expect changes to `CLAUDE.md`, the hook or the default limits to get the closest look: they change what the
bot does for everyone who pulls.
