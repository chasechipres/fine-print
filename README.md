# fine-print

[![tests](https://github.com/chasechipres/fine-print/actions/workflows/tests.yml/badge.svg)](https://github.com/chasechipres/fine-print/actions/workflows/tests.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue)
![uv](https://img.shields.io/badge/packaged%20with-uv-6340ac)
![Claude Code](https://img.shields.io/badge/runs%20on-Claude%20Code-d97757)

**fine-print is an autonomous paper trading agent: AI agents find, read and judge the news behind stocks, and tested
Python code places the orders, limits the risk and keeps score.**

Prices often take weeks to catch up with good company news. fine-print tries to profit from that: it buys shares after real
news (a guidance raise, a big contract, an approval) and holds them about 20 trading days. A few agents do the judging, each with
a fresh start and one job. Code does everything that has to be exact: the size, the stops, the limits, the record.

It runs unattended three times a day on a free cloud server, on a **paper account** filled at live Robinhood quotes. Whether it
makes money is an open question, and answering it honestly is the point.

> **Experimental, and paper only.** The strategy has no way to place a live order. The published evidence says this kind of edge
> is small and that costs can eat it, so treat the results as a test.

## See that it works

Already set up? A [system timer](docs/cloud.md#start-the-trader) starts each run, and every run gets the newest code first, so there's
nothing to restart. To see that it works, and to do a run that was missed:

```sh
cd ~/fine-print && uv run fp run check     # signed in, nothing billed, a live quote
uv run fp run                              # the run that's due now, if one is
```

First time here? Start with [Run it](#run-it).

[Architecture](#architecture) · [A trading day](#a-trading-day) · [What gets bought and sold](#what-gets-bought-and-sold)
· [Is it working?](#is-it-working) · [Design decisions](#design-decisions) · [Tech stack](#tech-stack) · [Project layout](#project-layout)
· [Run it](#run-it) · [Tests](#tests) · [Docs](#docs)

## Architecture

```mermaid
flowchart LR
    subgraph IN [Sources, all free]
        S1["SEC 8-K live feed"]
        S2["Alpaca headlines"]
        S3["GlobeNewswire<br/>PR Newswire"]
        S4["Robinhood scans<br/>earnings calendar"]
        S5["Web search"]
    end
    subgraph AG [Agents · judgment]
        F{{"Finder<br/>what's worth reading?"}}
        R{{"Readers<br/>what does it say?"}}
        D{{"Decider · Fable 5.2<br/>a good buy for 20 days?"}}
        D2{{"Second opinion<br/>same question, only logged"}}
        V{{"Reviewer<br/>keep, sell, hold longer?"}}
    end
    subgraph CODE [fineprint package · limits]
        B["Checks + size<br/>fp buy"]
        X["Stops + exits<br/>fp exits"]
    end
    P[("Paper account")]
    L[("private/<br/>every answer and why")]
    M["Scoring against SPY<br/>fp summary"]
    S1 & S2 & S3 & S4 & S5 --> F
    F --> R -->|facts, not opinions| D & D2
    D2 -.->|only if Fable can't answer| B
    D -->|buy| B --> P
    P --> V --> X --> P
    F & R & D & D2 & V -.-> L --> M
```

- **Agents judge.** Each one starts with no memory of the others' work. The decider gets the reader's facts and quotes but not its
  opinions, and has to write the case against a stock before it can say buy. It can't search the web or see the logs. It runs on Claude Fable 5.2. A second agent answers the
  same question on the model Claude Code uses by default: that's logged and scored, and trades only when Fable couldn't answer. The reviewer isn't the one that bought. They live in
  [.claude/agents](.claude/agents).
- **Code protects.** Size, position count, price and trading-volume floors, a second price source, the safety stop, the daily count,
  the loss stops and the trading window are plain Python with tests. An agent can't talk its way past them.
- **The hook enforces.** A Claude Code `PreToolUse` hook sees every Robinhood tool call and refuses every real order while paper
  trading is on. What it can't parse, it refuses.

## A trading day

A timer starts three runs, and code goes through each one (`fp run`). It starts every agent on its own with a time limit, so one that
hangs or fails is stopped and the day goes on. What sells or protects never waits for an agent.

```mermaid
sequenceDiagram
    autonumber
    participant S as Timer
    participant C as fp run
    participant A as Agents
    participant F as Checks + account
    S->>C: 9:00 ET morning run
    C->>A: finder: what has news worth reading?
    C->>A: readers, about 6 stocks each, side by side
    C->>A: too few with real news? a wider search
    S->>C: 13:00 ET afternoon run
    C->>F: exits: stops hit, what's due
    C->>A: reviewer: keep, sell, extend, raise a stop, swap?
    C->>F: sell what's due
    C->>A: finder and readers: what's new since this morning
    C->>A: decider and second opinion, apart: which are good buys for 20 days?
    C->>F: settle: enough to buy?
    C->>A: if not: search wider, read the closest ones deeper, decide again
    C->>F: the swap, then the best picks, before the close
    S->>C: 16:10 ET record run
    C->>F: raise the stops, log the account, follow every read
```

| Run | When (ET) | What happens |
|---|---|---|
| **Morning** | 9:00 | the finder goes through every source and picks up to 50 stocks a day; the readers open the filings and fill a fixed form for each. Too few with real news: it searches wider |
| **Afternoon** | 13:00 | stops, the reviewer and every sale first; then a second look for new news, the decider, more research if there are fewer than two picks, and buys in the last hour |
| **Record** | 16:10 | the stops move up, the account is logged against SPY, and every stock read gets its 5- and 20-day result |
| **Weekly review** | Fridays | what was bought, sold and learned; rule changes are proposed, never made by Claude alone |

A missed run loses that day's reading, not the positions: the next run fills the stops that were hit and sells what was due.
What each run did is in `private/logs/runs.jsonl`, its agents' sessions are named after it (`fine-print morning finder`), and [CLAUDE.md](CLAUDE.md) tells a Claude session how to help with it.

## What gets bought and sold

1. **A buy** needs the decider's yes, from today or yesterday, with one exception: on a day when even the extra
   research leaves nothing to buy, it buys the pass with the highest chance and logs it as a **weak pick**. That needs a chance of 45%
   or more and no serious red flag, so some days end without a buy. The decider
   weighs whether the news lasts, how much is priced in, the next earnings report, the odds of a share sale, trading costs, and the
   market and what's already held. No single one is an automatic no.
2. **Code then checks** what an agent shouldn't decide: at most 20 positions of a twentieth of the account each, at most 5 in one
   sector and 3 new ones a day, a price of $5 or more, $5 million or more traded a day, a tight spread, and a quote that a second
   source agrees with. The quote is the one Robinhood gave in the last 2 minutes, recorded by a hook, so Claude never types a price.
   The pick with the highest chance goes first.
3. **The stop** starts 25% below the buy and follows the highest close up, 15% below it once the stock is up 20%. It never moves
   down. It rests as an order, and a stock that opens below it is filled at that open, not at the stop.
4. **A sale** comes after 20 trading days, before an earnings report (unless the decider chose to hold through it), at the stop, or
   when the reviewer finds that the reason for buying is broken. At day 20 the reviewer can hold 10 more days, again and again, if it
   would still buy the stock that day, with a chance that's scored later. It isn't shown the profit or loss. With every slot in use it
   may swap one holding for a clearly better pick: in one step, and if the new one can't be bought, the old one stays.

The numbers, the evidence behind them and what was left out are in [Strategy](docs/strategy.md).

## Is it working?

`fp summary` compares every agent with what it turned down, over the same 20 days and less SPY's move:

- the decider's buys against the stocks it passed on, and the finder's picks against the ones it left out and
  against random stocks from the same news
- the weak picks on their own: in the decider's score they count as the passes they were
- the decider against the second opinion: where they agreed, where they didn't, and how each side's picks did
- the reviewer's sales and extensions, and what each trade would have made with the first stop left alone or with no stop
- the account against SPY

One question was fixed before the first result: do the decider's buys beat what it passed on? There's no verdict before 60
finished buys over 12 weeks, and even then only a large edge would show. The count covers one version of the rules: changing what the
agents are asked starts it again. `fp quant` asks whether the paper record is more than luck.
Ideas that were dropped are in a graveyard with the reason (`fp graveyard`), so they aren't quietly tried again.

## Design decisions

- **One strategy.** Every agent, limit and log serves the same question: do shares bought on good news beat the market over
  the next weeks? A second idea running beside it would blur the answer.
- **Separate agents, so nobody grades their own work.** The one that found a stock doesn't read it, the one that read it doesn't
  decide, and the one that decided doesn't review it.
- **Judgment is loose, protection is fixed.** What makes a good buy used to be a list of cutoffs. Now an agent weighs those things and
  writes down why. Size, stops and loss limits stay in code.
- **Everything an agent says is logged with its reason,** the passes too. Without the passes there's nothing to compare the picks with.
- **Public code, private state.** The strategy and tests are public. Limits, reads, logs and the paper account live in `private/`,
  a separate private git repo cloned inside this one and ignored by it, synced with `fp sync`.
- **Docs are tested.** `tests/test_readme.py` checks the numbers and commands in the docs against the code.

## Tech stack

| Area | What |
|---|---|
| Agent | [Claude Code](https://claude.com/claude-code): the playbook in `CLAUDE.md`, the agents in `.claude/agents`, hooks on orders, quotes and the deciding agents, the `/setup` and `/trading-day` skills. `fp run` starts each agent with `claude -p` |
| Brokerage | Robinhood's MCP server (`robinhood-trading`) for scans, quotes and the earnings calendar; a built-in paper account for the fills |
| Code | Python 3.12, the standard library plus `yfinance`; managed with [uv](https://docs.astral.sh/uv/) |
| Data | SEC EDGAR, Alpaca news, GlobeNewswire and PR Newswire feeds, Yahoo Finance prices; all free |
| Testing and CI | `unittest`, GitHub Actions on Linux and Windows, a pre-commit hook that scans for secrets (gitleaks) and runs the tests |
| Publishing | optional: closed paper trades to a website's ingest API on each `fp sync` ([setup](docs/setup.md#publish-paper-trades-to-a-website-optional)) |
| Hosting | an always-free Oracle Cloud VM, with a systemd timer that starts the runs, optionally Tailscale ([guide](docs/cloud.md)) |

## Project layout

```
fine-print/
├── CLAUDE.md           what a Claude session here does, and the rules it keeps
├── .claude/            the agents, hook wiring, permission lists, the /setup and /trading-day skills
├── fineprint/          the `fp` command line: news, reads, the strategy, the paper account, limits, the hook, scoring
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
   private GitHub repo only you can see), and asks a few questions to fill in your settings.
3. **Do what only you can** (`/setup` ends with this checklist): `/mcp` → `robinhood-trading` → Authenticate,
   and your news keys in a `.env` file.
4. **Trade:** set the timer that starts the runs, best [on a free cloud server](docs/cloud.md), so your own computer doesn't have to
   stay on.

The repo is shared; your account isn't. Your limits, reads, journal and exit plans stay in `private/`.

## Tests

```sh
uv sync
uv run python -m unittest discover -s tests -t .
```

The tests need no brokerage account or API keys. They cover the strategy from the agents' answers to
the exits, the guardrails and the hook, the paper account and the scoring, and they check the docs against the code. CI
runs them on Linux and Windows for every pull request.

## Docs

| Doc | Read it when |
|---|---|
| [Strategy](docs/strategy.md) | why it might work, what each agent does, every rule and its reason, how it's measured |
| [Setup and settings](docs/setup.md) | installing, the news keys, what's in `private/`, changing limits or preferences |
| [Running it](docs/running.md) | the commands, a normal day, the paper account, more than one machine, troubleshooting |
| [Guardrails, exits and taxes](docs/safety.md) | what the hook blocks, how positions get out, wash sales and keeping the bot off your own stocks |
| [Run it 24/7 on a free cloud server](docs/cloud.md) | you don't want to leave your own computer on |
| [Contributing](CONTRIBUTING.md) | changing the shared code or rules, and the repo layout |
| [CLAUDE.md](CLAUDE.md) | what a Claude session in this folder does, and the rules it keeps |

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

Runs also pull and `uv sync` on their own, and each one starts its agents fresh: a change on `main`, to `CLAUDE.md` and `.claude/` too, is
live at the next run, with nothing to restart. Only a Claude session you have open keeps the rules it started with, until you open a new one.
`init` lists `new_limits_to_add`, settings your `guardrails.toml` doesn't have yet; copy them from
`templates/private/guardrails.toml` (the code's defaults apply until you do).
