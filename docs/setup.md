# Setup and settings

Installing it, what lives in your private folder, and how to change the rules for yourself. The short version is
the README's [Run it](../README.md#run-it).

- [Install](#install) · [News and filings](#news-and-filings) · [Your private folder](#your-private-folder)
  · [Make it yours](#make-it-yours)

## Install

| | macOS / Linux | Windows (PowerShell) |
|---|---|---|
| **1. Tools** | `brew install git gh uv gitleaks` | `winget install Git.Git GitHub.cli astral-sh.uv Gitleaks.Gitleaks Microsoft.PowerShell`, then **reopen the terminal** |

Install [Claude Code](https://claude.com/claude-code) too. The rest is the same on both:

```sh
gh auth login --web --git-protocol https
gh auth setup-git
gh repo clone chasechipres/fine-print
cd fine-print
claude                                     # then: /setup
```

`/setup` does the rest and can be re-run any time: it checks the tools (with the install line for your OS if
one is missing), runs `uv sync` and `git config core.hooksPath .githooks`, logs `gh` in with you, runs `fp init`
(below), and fills in your settings from a few questions. It finishes with the steps only you can do:
`/mcp` → robinhood-trading → Authenticate, your news keys, and the session-start command. By hand, those middle
steps are `uv sync`, `git config core.hooksPath .githooks` and `uv run fp init --github`. The hook finds the
right venv Python on either OS, so `.claude/settings.json` is shared.

## News and filings

Robinhood's MCP has no news, and its same-day filings show up hours late, so the bot reads free sources directly.
GlobeNewswire and PR Newswire need no keys; the SEC and Alpaca need these. Set three variables in your shell profile, or in a `.env` file at the repo root (git-ignored, and
Claude can't read it):

```sh
FP_SEC_USER_AGENT="fine-print you@example.com"   # the SEC asks automated clients to name a contact
ALPACA_API_KEY_ID=...                            # a free Alpaca account: API keys, paper is fine
ALPACA_API_SECRET_KEY=...
```

Check them with `uv run fp news NVDA --hours 72`: no `filings_error` or `news_error` means both work. Without them
the finder has only the press-release wires, the scans and web search.

## Publish paper trades to a website (optional)

Off by default. To show the paper account's closed trades on a website that runs the
[personal-website](https://github.com/chasechipres/personal-website#trade-ingestion) ingest API, add its token to
the same `.env` (or your shell) on the machine that trades:

```sh
INGEST_TOKEN=...                                  # the API's bearer token
FP_INGEST_URL=https://example.com/api/ingest/trades   # optional; defaults to chasechipres.com's
```

Then every `fp sync` sends each fill of every closed paper position (buy and sell: instrument, side, quantity,
fill price and time) once, with an idempotency key per fill. The site works out percentages from them; no account
value, cash or P/L is sent, positions still open are held back until they close, and live trades are never sent.
Publishing never places an order or stops a sync: if the site can't be reached, the next sync tries again.
`uv run fp site status` shows what's pending without sending; `uv run fp site push` sends now. Fill times are read
as the trading machine's local time, as the paper account writes them.

## Your private folder

Everything about you and your account lives in `private/`: its own git repo, ignored by this one, so nothing
personal lands in the shared repo.

| File | What it holds | Who edits it |
|---|---|---|
| `guardrails.toml` | your limits and blocked symbols (the hook enforces them) | you (Claude asks first) |
| `CLAUDE.md` | autonomy grant, account goal, time zone and cron times, why each symbol is blocked | you |
| `README.md` | your track record | `fp record --readme` |
| `reads/` | one read per stock per day: the form the reader agent filled and the quotes behind it | Claude, via `fp read` |
| `notes/` | weekly reviews | Claude |
| `exam/` | saved documents with the right answers, to test the agents on | `fp exam add`, then you or Claude check them |
| `logs/` | every agent's answers and every order, with the reasons ([the list](running.md#track-your-performance)) | Claude, via `fp` |
| `state/` | `plans.json`, `ledger.jsonl`, `session.lock`, `paper_account.json` (synced); `account.json` (never leaves the machine) | `fp` and the hook |

**Pick how it's stored:**

- `fp init --github` **(recommended):** creates `github.com/<you>/fine-print-private`, private, and every run's
  `fp sync` pushes to it. A second machine or a dead disk loses nothing.
- `fp init`: local only. Still committed each run for history; back it up yourself. Add GitHub later with `--github`.
- `fp init --clone`: a second machine ([more](running.md#using-more-than-one-machine)).

Both flags take a name or URL (`--github my-data`, `--clone <URL>`). `init` never overwrites a file, and
`fp init --check` reports what's set up. Until `private/guardrails.toml` exists, the hook refuses every order.
The [templates](../templates/private) are a complete example; every line meant for you is marked `EDIT` with a
cautious alternative.

## Make it yours

Rules come in three layers, from hardest to softest:

| Layer | File | What goes in it | Enforced by |
|---|---|---|---|
| **Hard limits** | `private/guardrails.toml` | size per order and per day, daily loss stop, drawdown pause, blocked symbols | the hook, on every order |
| **Your instructions** | `private/CLAUDE.md` | autonomy, goal, time zone, standing preferences, in plain English | Claude; wins over the playbook |
| **The playbook** | `CLAUDE.md`, `.claude/agents/` and the settings at the top of `fineprint/strategy.py` (shared) | what each agent looks for, how long to hold, size, stops | Claude and the code; the same for everyone |

```toml
[limits]
max_order_pct = 50              # max stock order, % of the account
max_order_usd = 1000            # also cap in dollars (any max_<name>_pct takes a _usd partner)
max_new_positions_per_day = 2

[[blocked]]                     # never trade these in either direction
name = "never here"
symbols = ["AAPL", "MSFT"]
until = ""                      # or "YYYY-MM-DD" for a block that expires
```

Examples for `private/CLAUDE.md`: "Ask me before every entry." · "No biotech." · "No stock under $10." ·
"Tell me what you bought each day." · "My computer is on Central time." To change a rule for
everyone, open a pull request (`main` is protected; see [CONTRIBUTING.md](../CONTRIBUTING.md)). Weekly reviews
propose rule changes; you decide. Blocking a fund? Block its lookalikes too: see
[Wash sales and taxes](safety.md#wash-sales-and-taxes). Stocks you hold or sell elsewhere don't need a block:
[your own stocks](safety.md#your-own-stocks) keeps that list by itself.
