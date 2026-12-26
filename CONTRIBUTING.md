# Contributing

Thanks for helping. This repo places real orders, so changes go through review, and anything that touches the
guardrails needs a test. Changes made with Claude follow the same rules (CLAUDE.md's "Changing this repo").

## Get set up

Follow [Setup](docs/setup.md#install), then type `/setup` in `claude`. You need your own private folder
(`fp init`) only to run cycles; the tests don't use it.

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
├── .claude/                guardrail hooks, permission lists, the /setup and /trading-day skills
├── .githooks/              pre-commit: secret scan (both repos) + tests; commit-msg: no Claude or AI attribution
├── docs/                   strategy, setup, running it, guardrails and exits, the 24/7 cloud server
├── fineprint/
│   ├── __init__.py         the command line (`fp`)
│   ├── paths.py            where everything lives
│   ├── init.py             set up and sync private/
│   ├── hook.py             pre/post hooks on every Robinhood call
│   ├── guardrails.py       order checks
│   ├── exits.py            exit plans and the exit check
│   ├── monitor.py          the watcher: wakes the session when a level is crossed
│   ├── paper.py            paper trading: a simulated account that takes the orders instead of Robinhood
│   ├── site.py             optional: closed paper trades to a website's ingest API, on `fp sync` (no orders)
│   ├── dailyloss.py        daily loss stop, weekly loss stop (paper) and drawdown pause
│   ├── setupstop.py        the setup drawdown stop: a setup past its test's worst drawdown stops (paper)
│   ├── graveyard.py        rejected and retired setups, with the rule and reason, so they aren't retested
│   ├── quant.py            the five quant checks on each setup's paper record: luck, tries, edge, size, sealed
│   ├── news.py             SEC filings (EDGAR) and news headlines (Alpaca) for the reads
│   ├── reads.py            the catalyst read: the form Claude fills, stored and calibrated
│   ├── gate.py             a strategy's entry rules, and the opening-range order
│   ├── fades.py            fade tracking: a simulated same-day short per read (measurement only)
│   ├── afterhours.py       the after-hours entry test: evening reads, entries simulated from bars (paper only)
│   ├── vwapentry.py        the VWAP second entry: passing reads with no 9:30 breakout, simulated (measurement only)
│   ├── shadow.py           shadow trades: the day's top five reads bought at the open, simulated (measurement only)
│   ├── outcomes.py         what every read's stock did next, and whether the reads predicted it (measurement only)
│   ├── books.py            four strategies side by side on simulated money, against SPY and their controls (no orders)
│   ├── dealergamma.py      SPY's net dealer gamma from Yahoo's option chain, for the gamma book
│   ├── replay.py           steady and bounce on past prices, by the live books' own code: verdicts fixed in advance (no orders)
│   ├── replaydata.py       the past drops and their news for that replay (Alpaca, EDGAR), kept in replay-data/
│   ├── scan.py             merges a scan's pages (200 rows each), says when it's short and why names were skipped
│   ├── scanrank.py         ranks the pre-market gappers by this morning's volume against a normal day
│   ├── options.py          the option for a pick: implied vs expected move, a call, a debit spread or none
│   ├── winprob.py          the win-chance log: a forecast per shortlisted pick, Brier score and calibration (paper)
│   ├── overnight.py        where a gap formed (by 4 AM ET or pre-market) and its overnight volume, for the read
│   ├── sizing.py           position size for a fixed % risk
│   ├── preflight.py        pre-trade checklist
│   ├── leveraged.py        single-stock leveraged funds, so a fund on a blocked stock is blocked too
│   ├── lock.py             one machine at a time
│   ├── record.py           track record
│   ├── washlog.py          wash-sale log (logging only)
│   ├── market.py           technicals, each read's ATR and ADX, fundamentals, daily closes and intraday bars (Yahoo; past 1-minute bars from Alpaca)
│   └── indicators.py       EMA, RSI, ATR, ADX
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
4. Test: `uv run python -m unittest discover -s tests -t .` (or `uv run pytest`). The pre-commit hook runs the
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
- **Trading impact:** what this changes about orders, limits, exits or the cycle, or "none". A `CLAUDE.md` or
  `.claude/` change makes running sessions ask for a restart; say so.
- **Testing:** the commands run and their result (e.g. "unittest: 149 passed"), plus anything checked by hand.

## Merging

Only the maintainer (and collaborators with write access) can merge. A PR is merged when:

- CI passes: GitHub Actions runs the tests on Linux and Windows for every PR, and `main` won't accept
  a merge until both pass,
- the branch is up to date with `main` (if `main` moved, click **Update branch** on the PR; CI runs again),
- the maintainer has reviewed it, and
- it's one topic with nothing personal in it.

It's merged with **squash**, so the PR title becomes the commit on `main`, and the branch is deleted afterward.
Expect changes to `CLAUDE.md`, the hook or the default limits to get the closest look: they change how real
money is traded for everyone who pulls.
