# fine-print

A Claude Code session that trades a small Robinhood **agentic** account (or a paper account first) on
**stocks in play**: the handful of stocks gapping each morning on news. Claude reads the news and SEC filings
behind each one and fills a fixed form; code decides whether it's a trade; a mechanical opening-range breakout
times it, and it's traded with options only (a call or a call debit spread, when one clears its costs); the
exit engine gets it out the same day. A hook enforces hard limits on every order.

The repo is shared; your account isn't. Your limits, reads, journal and exit plans live in `private/`, your own
private git repo inside this folder.

> **Experimental software that trades real money.** Start on paper, and fund the agentic account only with money
> you can lose. That balance is the real upper bound on what can go wrong.

## Quick start

**You need:** a Robinhood **agentic** sub-account (paper trading still reads its quotes),
[Claude Code](https://claude.com/claude-code) on a Pro or Max plan, a GitHub account, and a free
[Alpaca](https://alpaca.markets) account for its news and price-history APIs.

1. **Install and clone** ([Setup](docs/setup.md#install)), then start `claude` in the folder.
2. **Type `/setup`.** It checks your tools, runs `uv sync` and the git hooks, makes your private folder (a
   private GitHub repo only you can see), and asks a few questions to fill in your settings, paper or live
   included.
3. **Do what only you can** (`/setup` ends with this checklist): `/mcp` → `robinhood-trading` → Authenticate,
   and your news keys in a `.env` file.
4. **Trade:** type `/trading-day` before 9:00am ET. It runs the rest of the day on its own.

## How it works

```mermaid
flowchart LR
    S["Robinhood scan<br/>gappers at 9:00 ET"] --> R{{"Claude reads<br/>news + filings"}}
    N["fp news<br/>EDGAR + Alpaca"] --> R
    R -->|"fp read add<br/>(a fixed form)"| F[("private/reads/")]
    F --> G["fp gate<br/>entry rules in code"]
    G -->|passes| O["fp orb + fp opt<br/>breakout levels, the option, size"]
    O -->|order tool call| H["Guardrail hook<br/>fineprint hook pre"]
    H -->|allow| RH["Robinhood MCP<br/>or fp paper"]
    H -.->|deny + reason| R
    RH --> X["exit check + watcher<br/>flat by 15:50 ET"]
```

**Claude reports; code decides.** Claude's job is to read well: what happened, whether it's new, how material it
is, whether the gap already prices it in, with the exact quote behind each answer, then argue the other side. The
entry rules, the order, the size and the exits are code, so they can be tested and measured. Every Robinhood call
still passes through the hook, and anything it can't verify is refused.

| Step | When | What |
|---|---|---|
| **Pre-market** | 9:00 ET | scan the gappers (every page of them), read up to 15 plus 5 large caps, gate each read, shortlist at most 3 |
| **Open** | 9:36 ET | the first 5 minutes' range; a buy stop-limit just above its high, stop at its low, target at 2R |
| **Exit loop** | all day | the watcher wakes Claude on a level; unfilled entries are cancelled at 10:30; everything is sold by 15:50 |
| **After the close** | 16:10 ET | journal, track record, calibration; a weekly review on Fridays |

Every trade risks **5% of the account** by default, and the open is the only entry window. Whether the reads add
an edge is measured, not assumed: `fp calibrate` checks whether high scores beat low ones ([how](docs/strategy.md)).
The full rules are in [CLAUDE.md](CLAUDE.md).

## Docs

| Doc | Read it when |
|---|---|
| [Strategy](docs/strategy.md) | the stocks-in-play strategy, what Claude reads, how a read becomes an order, how it's measured |
| [Setup and settings](docs/setup.md) | installing, the news keys, what's in `private/`, changing limits or preferences |
| [Running it](docs/running.md) | the commands, a normal day, paper and live, more than one machine, troubleshooting |
| [Guardrails, exits and taxes](docs/safety.md) | what the hook blocks, how positions get out, wash sales |
| [Run it 24/7 on a free cloud server](docs/cloud.md) | you don't want to leave your own computer on |
| [Contributing](CONTRIBUTING.md) | changing the shared code or rules, and the repo layout |

## Updating

The session-start command in [Running it](docs/running.md#using-more-than-one-machine) does it. By hand:

```sh
git pull && uv sync                       # new code, rules and dependencies
uv run fp init                            # adds new template files; never overwrites yours
```

The repo's git hooks are versioned in `.githooks/` (`/setup` turns them on). On a clone that skipped `/setup`, run
`git config core.hooksPath .githooks` once: the pre-commit hook scans for secrets and runs the tests, and the
commit-msg hook refuses Claude or AI attribution lines.

Cycles also pull and `uv sync` on their own, but a running session keeps the `CLAUDE.md` it started with: when a
pull changes `CLAUDE.md` or `.claude/`, Claude finishes the exit check, skips new entries and asks you to restart.
`init` lists `new_limits_to_add`, settings your `guardrails.toml` doesn't have yet; copy them from
`templates/private/guardrails.toml` (the code's defaults apply until you do).

This project was rh-gex-trader, which traded on a paid X account's gamma posts. Its history is still in git.
**Moving a machine from rh-gex-trader:** pull, `uv sync`, then run `uv run fp init --fresh` once, before any
session starts there. It removes the old strategy's files and track record from `private/` (git history keeps
them; the wash-sale log stays) and starts the fine-print paper account. Add `--cash 1500` on the first machine
only; the others pick the account up from the private repo.
