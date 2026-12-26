# Setup and settings

Installing it, what lives in your private folder, and how to change the rules for yourself. The short version is
the README's [Quick start](../README.md#quick-start).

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

Robinhood's MCP has no news, and its same-day filings show up hours late, so `fp news` reads two free sources
directly. Set three variables in your shell profile, or in a `.env` file at the repo root (git-ignored, and
Claude can't read it):

```sh
FP_SEC_USER_AGENT="fine-print you@example.com"   # the SEC asks automated clients to name a contact
ALPACA_API_KEY_ID=...                            # a free Alpaca account: API keys, paper is fine
ALPACA_API_SECRET_KEY=...
```

Check them with `uv run fp news NVDA --hours 72`: no `filings_error` or `news_error` means both work. Without them
the reads fall back to Robinhood's filings, and a move nothing explains is read as `none_found`.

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
| `CLAUDE.md` | autonomy grant, paper or live, account goal, time zone and cron times, why each symbol is blocked | you |
| `README.md` | your track record | `fp record --readme` |
| `reads/` | one read per candidate per day: the form Claude filled and the quotes behind it | Claude, via `fp read` |
| `notes/` | weekly reviews | Claude |
| `logs/` | `journal.jsonl` (every decision, citing its read), `wash_sales.jsonl` (loss exits), `fades.jsonl` (fade tracking), `afterhours.jsonl` (the after-hours test), `vwap.jsonl` (the VWAP second entry), `shadow.jsonl` (shadow trades), `outcomes.jsonl` (what every read's stock did next), `winprob.jsonl` (the win-chance log), `graveyard.jsonl` (rejected and retired setups), `options.jsonl` (each pick's option choice), `liquidity.jsonl` (each liquidity skip), `books.jsonl`, `drops.jsonl` and `gamma.jsonl` (the strategy books) | Claude, via `fp` |
| `state/` | `plans.json`, `ledger.jsonl`, `session.lock`, `paper_account.json` (synced); `account.json` (never leaves the machine) | `fp` and the hook |

**Pick how it's stored:**

- `fp init --github` **(recommended):** creates `github.com/<you>/fine-print-private`, private, and every cycle's
  `fp sync` pushes to it. A second machine or a dead disk loses nothing.
- `fp init`: local only. Still committed each cycle for history; back it up yourself. Add GitHub later with `--github`.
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
| **Your instructions** | `private/CLAUDE.md` | autonomy, paper or live, goal, time zone, standing preferences, in plain English | Claude; wins over the playbook |
| **The playbook** | `CLAUDE.md` (shared) and `fineprint/gate.py` | how Claude reads, how a read becomes an order, exits | Claude and the code; the same for everyone |

```toml
[limits]
max_order_pct = 50              # max stock order, % of the account
max_order_usd = 1000            # also cap in dollars (any max_<name>_pct takes a _usd partner)
max_new_positions_per_day = 2

[[blocked]]                     # never trade these (or their options) in either direction
name = "held in my IRA"
symbols = ["AAPL", "MSFT"]
until = ""                      # or "YYYY-MM-DD" for a block that expires
```

Examples for `private/CLAUDE.md`: "Ask me before every entry." · "No biotech." · "Risk 2% per trade." ·
"Notify me with the shortlist before the open." · "My computer is on Central time." To change a rule for
everyone, open a pull request (`main` is protected; see [CONTRIBUTING.md](../CONTRIBUTING.md)). Weekly reviews
propose rule changes; you decide. Blocking a fund? Block its lookalikes too: see
[Wash sales and taxes](safety.md#wash-sales-and-taxes).
