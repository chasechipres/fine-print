# fine-print

[![tests](https://github.com/chasechipres/fine-print/actions/workflows/tests.yml/badge.svg)](https://github.com/chasechipres/fine-print/actions/workflows/tests.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue)
![uv](https://img.shields.io/badge/packaged%20with-uv-6340ac)
![Claude Code](https://img.shields.io/badge/runs%20on-Claude%20Code-d97757)

**fine-print is an autonomous trading agent: a Claude Code session reads the news and SEC filings behind each
stock gapping at the open, and tested Python code decides whether, when and how much to trade.**

Every morning a few stocks gap on real news: earnings, a guidance raise, a contract, an FDA approval. On a
scanner they all look the same; the difference is in the fine print. fine-print has Claude read the primary
documents behind each one and fill a fixed, quoted form (a **read**). Code then gates the read, times the entry
with a mechanical opening-range breakout, picks an option (a call, a call debit spread, or nothing), sizes it and
gets out the same day. Every order goes through a guardrail hook that fails closed.

It runs unattended on a schedule, on a free cloud server, and right now it trades **options only, on a paper
account** that fills against live Robinhood quotes.

> **Experimental software that can trade real money.** Start on paper, and fund a live account only with money
> you can lose. That balance is the real upper bound on what can go wrong.

## Start or restart it

Already set up? Exit Claude (Ctrl+C twice) and paste this one line. It updates Claude Code, pulls the code, updates
the dependencies, pulls your private folder, then opens a session that checks for open positions and puts the
schedule back:

```sh
cd ~/fine-print && { claude update; git pull --ff-only; uv sync; uv run fp sync --pull; claude --permission-mode auto "Run an exit check per CLAUDE.md, then check CronList and schedule any missing cycles per CLAUDE.md's Schedule section. No duplicates."; }
```

The schedule lives inside the session, so leave it open: on a server, run it in tmux and detach with `Ctrl+b`, then
`d`. First time here? Start with [Run it](#run-it).

[Architecture](#architecture) · [A trading day](#a-trading-day) · [From read to options trade](#from-read-to-options-trade)
· [Strategy books](#strategy-books) · [Design decisions](#design-decisions) · [Tech stack](#tech-stack) · [Project layout](#project-layout)
· [Run it](#run-it) · [Tests](#tests) · [Docs](#docs)

## Architecture

```mermaid
flowchart LR
    subgraph IN [Inputs]
        SC["Robinhood scanner<br/>gappers, every page"]
        NW["SEC EDGAR + Alpaca news<br/>fp news"]
    end
    subgraph CL [Claude Code session · judgment]
        RD{{"Read the documents<br/>fill the fixed form"}}
        CH{{"Challenge pass<br/>broken = no trade"}}
    end
    subgraph CODE [fineprint package · decisions]
        GT["Gate<br/>fp gate"]
        ORB["Opening range<br/>fp orb"]
        OPT["Option pick + size<br/>fp opt"]
        PF["Preflight + exit plan<br/>fp preflight · fp plan"]
    end
    subgraph EX [Execution]
        HK["Guardrail hook<br/>every order, fails closed"]
        PP["Paper account<br/>fp paper"]
        RH["Robinhood MCP<br/>live mode"]
    end
    subgraph PRIV [private/ · a separate private repo]
        RS[("reads")]
        JN[("journal + ledger")]
        PL[("exit plans")]
    end
    SC --> RD
    NW --> RD
    RD --> CH --> RS
    RS --> GT -->|passes| ORB --> OPT --> PF --> HK
    GT -->|fails: skip| JN
    PF --> PL
    HK -->|paper| PP
    HK -->|live| RH
    HK -.->|deny + reason| RD
    PP --> JN
    PL --> MON["Watcher + exit check<br/>fp monitor · fp exits"]
    MON -->|stop, target or 15:50 ET| HK
```

Three layers, each with one job:

- **Claude reports.** It reads 8-Ks, press releases and headlines and fills a fixed form: the catalyst type,
  whether it's new, materiality on a written 1-5 rubric, whether the gap understates or overstates the news, red
  flags, and the exact quote behind every field. A fact the sources don't state is `null`, never a guess. A
  second pass argues the other side: it can break a read (no trade), never raise it.
- **Code decides.** The entry rules, the entry level, the option, the size and the exits are plain Python in
  `fineprint/`, covered by unit tests, so they can be measured and changed on purpose instead of drifting with a
  prompt.
- **The hook enforces.** A Claude Code `PreToolUse` hook sees every Robinhood tool call. Orders are normalized and
  checked against hard limits (blocked symbols, the trading window, order size, the daily count, a daily loss
  stop, a drawdown pause, an exit plan on file); anything it can't parse or verify is refused. In paper mode it
  refuses every real order, and the same checks run in `fp paper order`, plus a weekly loss stop and a setup
  drawdown stop that only the paper account has for now.

## A trading day

The session schedules one-shot jobs for each cycle, and [CLAUDE.md](CLAUDE.md) is the playbook it follows in
each one.

```mermaid
sequenceDiagram
    autonumber
    participant S as Schedule
    participant C as Claude
    participant F as fineprint
    participant H as Hook
    participant A as Paper account
    S->>C: 9:00 ET pre-market cycle
    C->>F: exit check, session lock
    C->>F: merge every scan page, rank by this morning's volume
    loop up to 15 gappers + 5 large caps
        C->>F: fp news, fp overnight
        C->>F: fp read add (the form)
        C->>F: fp gate
    end
    C->>F: shortlist at most 3, journal the skips, log a win chance
    S->>C: 9:36 ET open cycle
    C->>F: fp orb (levels), fp preflight, fp plan add
    F-->>C: the watcher sees the stock cross its trigger
    C->>F: fp opt pick (call, debit spread or none)
    C->>H: buy at the limit
    H->>A: allowed, filled against live quotes
    loop exit loop, all day
        F-->>C: STOP_HIT, TARGET_HIT or AT_1R
        C->>H: sell or raise the stop
    end
    Note over C,A: anything still open is sold by 15:50 ET
    S->>C: 16:10 ET after the close
    C->>F: fp record, fp calibrate, fp fades, fp vwap, fp shadow, fp ah, fp books
    S->>C: 16:20 ET evening cycle, paper test
    C->>F: read after-close news, simulate an after-hours entry
```

| Cycle | When (ET) | What happens |
|---|---|---|
| **Pre-market** | 9:00 | page through every scan match, drop leveraged funds, rank by this morning's volume, read up to 15 gappers plus 5 large caps, gate each read, shortlist at most 3 |
| **Open** | 9:36 | the first 5 minutes' range sets the trigger, stop and 2R target on the stock; the entry happens when the stock breaks out, or not at all after 10:30 |
| **Exit loop** | all day | a model-free watcher polls quotes and wakes Claude only when a level is crossed; everything is sold by 15:50 |
| **After the close** | 16:10 | journal, track record, calibration, and the measurement-only tests below |
| **Evening** | 16:20 | paper only: scans for stocks up 4%+ since the close (the after-hours move, not the day's), reads after-close news and simulates an after-hours entry beside the 9:30 one |
| **Weekly review** | Fridays | a written review of calibration, fades, entries and options; rule changes are proposed, never made by Claude alone |

## From read to options trade

1. **Gate** (`fp gate`): a real catalyst type, new, materiality at least 4 (3 on the earnings path), not
   broken by the challenge pass, a gap of 4% or more (2% for a company worth $10B or more), a gap that doesn't
   already price the news in, no red flags, enough confidence. Any fail is a skip, journaled against the read.
2. **Shortlist:** at most 3 a day, ranked by materiality, then by how much the gap understates the news.
3. **Opening range** (`fp orb`): the first 5 minutes' high and low become a breakout trigger, a stop at the
   range's low and a target at 2R, all on the stock.
4. **Preflight and plan** (`fp preflight`, `fp plan add`): account-level rules (reward:risk, earnings, sector
   and open-risk caps, no revenge trades) and an exit plan on file before any order, or the hook refuses it.
5. **The option** (`fp opt pick`): the read's expected move is set against the move the option price implies.
   If the read expects more and a call's expected gain beats its spread and a day of decay, it buys the call;
   otherwise a call debit spread if that clears both legs' costs; otherwise nothing. Thin options are no trade:
   every leg needs a spread within 10% of its mid (20% for a spread's short call), open interest of 100 or more
   and a quote under 120 seconds old (a quote with no time only warns), and each failed check is logged with its
   value and limit. The expiry is the nearest
   at least 3 days out (never 0DTE). Size: a stop-out costs about 5% of the account, and never more debit than
   the hook's option limit.
6. **Place it:** a limit order through the hook into the paper account (or Robinhood, live), journaled with the
   read it came from.
7. **Exits:** the stop is watched on the stock (options have no resting stop), moves to breakeven at 1R, the 2R
   target sells it all, and every position is flat by 15:50 ET. The worst case on any position is its debit.

Whether the reads add an edge is **measured, not assumed**. `fp outcomes` follows every read's stock for five
sessions, traded or not, and asks whether the ones the reads favor beat the gappers they turned down. `fp calibrate` checks whether high scores beat low
ones, `fp winprob` scores Claude's pre-trade win chances with a Brier score, and four shadow strategies log
simulated trades without placing orders: fading gaps that overstate their news (`fp fades`), a second entry back
above VWAP (`fp vwap`), an after-hours entry (`fp ah`), and shadow trades (`fp shadow`): the day's top five reads
bought at the open, whatever the gate said, so the record grows by five trades a day even when no breakout fires
(the after-close cycle runs it daily). Each read also logs the stock's ATR and ADX, so the
record can later show whether trending stocks did better. Every idea that's turned down or stopped goes to a
graveyard with the reason (`fp graveyard`), so it isn't quietly retested, and two paper kill switches cap the
cost of being wrong: no new entries for the rest of the week after an 8% weekly loss, and a setup stops once its
paper drawdown is deeper than its test ever showed. `fp paper costs` shows what the paper fills left out: the P/L at the ask and
the bid, the spread paid, how late the exit was. `fp quant` puts each setup's paper record through five checks before its
result counts as more than luck: could no-edge traders have drawn it, does it clear the bar for
every idea tried, what is one trade worth after costs, what drawdown its size brings, and does the forward record
keep the earlier test's sign. The details are in [Strategy](docs/strategy.md).

## Strategy books

The 9:30 breakout is one idea, and it rarely trades. `fp books` runs four others side by side, each on its own simulated
$10,000 from the same day, with the same costs, against SPY. None of them places an order.

| Book | What it does | Who should be on the other side | Its control |
|---|---|---|---|
| **drift** | buys good-news gappers and holds 20 sessions | investors who are slow to act on what the news says | the gappers Claude turned down |
| **bounce** | buys 10%+ one-day drops with no news behind them, holds 20 sessions | sellers who had to get out, or panicked | the drops that did have news |
| **gamma** | rides SPY's direction for the last half hour, only when dealers are short gamma | option dealers who must hedge into the close | the days dealers are long gamma |
| **steady** | holds less SPY when the market is wild, never more than 100% | nobody: it's a better-behaved way to hold the market | SPY |

Claude's part is reading: is the news real, and is there any news at all? The control book trades what Claude turned
down the same way, so the record shows whether the reading adds anything. `fp books summary` gives no verdict before 60
sessions, and the bar is raised because four ideas are being tried at once. The rules, the evidence for each and what
was left out are in [Strategy](docs/strategy.md#the-strategy-books).

Two of the four can also be tried on past prices, which can throw a bad idea out in an afternoon instead of months:
`fp replay` runs steady (SPY since 1993) and bounce (US stocks since 2016, failed ones included) through the live books'
own code, with pass and fail marks written down first. A fail rules an idea out; a pass still has to be earned live.
[How it works](docs/strategy.md#replaying-the-past).

## Design decisions

- **The model fills a form; it doesn't trade.** A free-form "should I buy this?" can't be tested or calibrated.
  A fixed form with a quote behind every field can be gated in code and scored against outcomes.
- **Fail closed at one choke point.** Every order, from any prompt, passes the same hook. It denies what it can't
  verify, and exits pass every limit so a limit can never trap a position.
- **Options only, debit only.** A long call or a call debit spread can lose at most what it cost, so the worst
  case on a position is a known number even if the session dies mid-trade.
- **Public code, private state.** The strategy, playbook and tests are public. Limits, reads, the journal, every
  test's log, exit plans and the paper account live in `private/`, a separate private git repo cloned inside this
  one and ignored by it, synced between machines with `fp sync`. A session lock keeps two machines from trading at once.
- **Docs are tested.** `tests/test_readme.py` checks the numbers and commands in the docs against the code, so a
  change that leaves the docs stale fails the commit.
- **Measure before changing a rule.** New ideas run as logging-only shadow tests first, and rule changes wait for
  enough samples and a weekly review.

## Tech stack

| Area | What |
|---|---|
| Agent | [Claude Code](https://claude.com/claude-code): the playbook in `CLAUDE.md`, `PreToolUse` and `PostToolUse` hooks, the `/setup` and `/trading-day` skills, scheduled one-shot jobs |
| Brokerage | Robinhood's MCP server (`robinhood-trading`) for scans, quotes, option chains and orders; a built-in paper account for simulated fills |
| Code | Python 3.12, the standard library plus `yfinance`; managed with [uv](https://docs.astral.sh/uv/) |
| Data | SEC EDGAR (filings), Alpaca's news and historical-bars APIs, Yahoo Finance |
| Testing and CI | `unittest` (pytest also runs it), GitHub Actions on Linux and Windows, a pre-commit hook that scans for secrets (gitleaks) and runs the tests |
| Publishing | optional: closed paper trades to a website's ingest API on each `fp sync` ([setup](docs/setup.md#publish-paper-trades-to-a-website-optional)) |
| Hosting | an always-free Oracle Cloud VM with `tmux`, optionally Tailscale ([guide](docs/cloud.md)) |

## Project layout

```
fine-print/
├── CLAUDE.md           the playbook the session follows each cycle
├── .claude/            hook wiring, permission lists, the /setup and /trading-day skills
├── fineprint/          the `fp` command line: reads, gate, sizing, options, exits, hook, paper account
├── tests/              unit tests, plus doc facts checked against the code
├── docs/               strategy, setup, running it, guardrails and exits, the cloud server
├── templates/private/  what `fp init` copies into a new private/ folder
├── .githooks/          secret scan and tests before a commit; no-attribution check on messages
└── private/            your own private repo (limits, reads, journal, plans), ignored here
```

Every module is listed with a one-line description in [CONTRIBUTING.md](CONTRIBUTING.md#repo-layout).

## Run it

**You need:** a Robinhood **agentic** sub-account (paper trading still reads its quotes),
[Claude Code](https://claude.com/claude-code) on a Pro or Max plan, a GitHub account, and a free
[Alpaca](https://alpaca.markets) account for its news and price-history APIs.

1. **Install and clone** ([Setup](docs/setup.md#install)), then start `claude` in the folder.
2. **Type `/setup`.** It checks your tools, runs `uv sync` and the git hooks, makes your private folder (a
   private GitHub repo only you can see), and asks a few questions to fill in your settings, paper or live
   included.
3. **Do what only you can** (`/setup` ends with this checklist): `/mcp` → `robinhood-trading` → Authenticate,
   and your news keys in a `.env` file.
4. **Trade:** type `/trading-day` before 9:00am ET. It runs the rest of the day on its own. To keep it running
   without leaving your own computer on, see [Run it 24/7 on a free cloud server](docs/cloud.md).

The repo is shared; your account isn't. Your limits, reads, journal and exit plans stay in `private/`.

## Tests

```sh
uv sync
uv run python -m unittest discover -s tests -t .     # or: uv run pytest
```

The tests need no brokerage account or API keys. They cover the guardrails and the hook, the gate, sizing,
option picks, exits, the paper account and the measurement tools, and they check the docs against the code. CI
runs them on Linux and Windows for every pull request.

## Docs

| Doc | Read it when |
|---|---|
| [Strategy](docs/strategy.md) | the stocks-in-play strategy, what Claude reads, how a read becomes an order, how it's measured |
| [Setup and settings](docs/setup.md) | installing, the news keys, what's in `private/`, changing limits or preferences |
| [Running it](docs/running.md) | the commands, a normal day, paper and live, more than one machine, troubleshooting |
| [Guardrails, exits and taxes](docs/safety.md) | what the hook blocks, how positions get out, wash sales |
| [Run it 24/7 on a free cloud server](docs/cloud.md) | you don't want to leave your own computer on |
| [Contributing](CONTRIBUTING.md) | changing the shared code or rules, and the repo layout |
| [CLAUDE.md](CLAUDE.md) | the full playbook, step by step |

## Updating

The session-start command in [Running it](docs/running.md#using-more-than-one-machine) does it. By hand:

```sh
git pull && uv sync                       # new code, rules and dependencies
uv run fp init                            # adds new template files; never overwrites yours
```

The repo's git hooks are versioned in `.githooks/` (`/setup` turns them on). On a clone that skipped `/setup`, run
`git config core.hooksPath .githooks` once: the pre-commit hook scans for secrets and runs the tests, and the
commit-msg hook refuses Claude or AI attribution lines. On a pull request, the `pr-text` check does the same, and removes
the footer Claude's cloud sessions add to its description.

Cycles also pull and `uv sync` on their own, but a running session keeps the `CLAUDE.md` it started with: when a
pull changes `CLAUDE.md` or `.claude/`, Claude finishes the exit check, skips new entries and asks you to restart.
`init` lists `new_limits_to_add`, settings your `guardrails.toml` doesn't have yet; copy them from
`templates/private/guardrails.toml` (the code's defaults apply until you do).

This project was rh-gex-trader, which traded on a paid X account's gamma posts. Its history is still in git.
**Moving a machine from rh-gex-trader:** pull, `uv sync`, then run `uv run fp init --fresh` once, before any
session starts there. It removes the old strategy's files and track record from `private/` (git history keeps
them; the wash-sale log stays) and starts the fine-print paper account. Add `--cash` with your starting paper cash
on the first machine only; the others pick the account up from the private repo.
