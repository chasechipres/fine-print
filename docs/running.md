# Running it

The commands, a normal day, paper and live, more than one machine, your track record, and fixes for common
problems.

- [Commands](#commands) · [A day](#a-day) · [Paper and live](#paper-and-live)
  · [Using more than one machine](#using-more-than-one-machine) · [Track your performance](#track-your-performance)
  · [Troubleshooting](#troubleshooting)

## Commands

| You type | What happens |
|---|---|
| `/setup` | Sets up this machine, or checks an existing setup |
| `/trading-day` | Starts the day: runs whichever cycle is due and schedules the rest |
| `run the pre-market cycle per CLAUDE.md` | Scan, read, gate, shortlist (9:00 ET) |
| `run the open cycle per CLAUDE.md` | Opening ranges, breakout orders (9:36 ET) |
| `run an exit check per CLAUDE.md` | Exits only: quick and cheap |
| `/loop run an exit check per CLAUDE.md` | Self-paced exit checks: the watcher (`fp monitor`) wakes it when a level is crossed or an entry triggers, plus a heartbeat of 10 min (an entry waiting, or an option held) or 60 min (nothing open) |
| `run the after-close cycle per CLAUDE.md` | Journal, track record, calibration, fade tracking (16:10 ET) |
| `run the evening cycle per CLAUDE.md` | Paper only: read after-close news, log after-hours test entries (16:20 ET) |

**A day:** type `/trading-day` before 9:00am ET. It schedules the open and after-close cycles and the exit loop,
which stops after the close and schedules tomorrow's cycles. Leave the session open and the computer awake; it
keeps going day to day. Entries happen only between 9:36 and 10:30 ET. `/model sonnet` stretches a Pro plan. To
run it around the clock without leaving your own computer on, see [Run it 24/7 on a free cloud server](cloud.md).

The tools work on their own too:

```sh
uv run fp news ORCL --hours 36                  # today's filings and headlines
uv run fp read list                             # today's reads
uv run fp gate ORCL                             # does today's read pass?
uv run fp orb ORCL --high 50 --low 49 --account 1500   # the breakout order and its size
uv run fp overnight ORCL --price 55 --gap-pct 6.5   # did the gap form by 4 AM ET? overnight volume (for the read)
uv run fp calibrate                             # reads and their trades' P/L by score, overnight data and ADX
uv run fp quant --by-trend                      # the quant checks, plus closed trades by the read's ADX and ATR %
uv run fp fades --summary                       # do gaps bigger than their news fade? (no orders)
uv run fp ah summary                            # after-hours test entries vs the 9:30 entries (no orders)
uv run fp vwap --summary                        # a second entry back above VWAP for reads with no breakout (no orders)
uv run fp shadow --since 2026-12-02             # the day's top five reads bought at the open, simulated (no orders)
uv run fp shadow --summary                      # the shadow record: passed vs rejected picks, breakout or not
uv run fp outcomes                              # log what each read's stock did over the next five sessions (no orders)
uv run fp outcomes --summary                    # did the reads predict it? every group against the other gappers
uv run fp books summary                         # four strategies side by side on simulated money, against SPY (no orders)
uv run fp books run                             # log every finished session the books don't have yet
uv run fp replay steady                         # the steady book on SPY since 1993 (seconds; no orders)
uv run fp replay fetch                          # past drops and their news, once, by hand: a few hours (below)
uv run fp replay bounce                         # the bounce book on those drops (about a minute)
uv run fp winprob summary                       # the win-chance log (paper): Brier score and calibration by bucket
uv run fp graveyard check vwap                  # was this idea rejected before, and why? (check before retesting it)
uv run fp graveyard setups                      # each paper setup's drawdown against its stop
uv run fp paper costs                           # what the paper fills left out: P/L at the ask and bid, spread, exit delay
uv run fp opt summary                           # option picks by choice: expected vs implied move, wins, P/L
uv run fp blocks                                # blocked symbols, limits, today's orders
uv run fp exits                                 # open plans vs current prices
uv run fp monitor --minutes 15                  # the watcher: exits with a JSON line on a level cross
uv run fp paper status                          # the paper account
uv run fp site status                           # closed paper trades waiting to publish (needs INGEST_TOKEN)
```

## A day

```mermaid
flowchart TD
    A["9:00 pre-market<br/>exit check · lock · scan"] --> R["read each gapper<br/>fp news → fp read add"]
    R --> G{"fp gate passes?"}
    G -->|no| K["journal: skip"]
    G -->|yes| S["shortlist (≤ 3)"]
    S --> O["9:36 open<br/>first 5 minutes' range → fp orb"]
    O --> P{"fp preflight passes?"}
    P -->|no| K
    P -->|yes| E["plan add → buy stop-limit<br/>→ GTC stop once filled"]
    E --> X["exit loop<br/>cancel unfilled at 10:30 · 2R target · flat by 15:50"]
    X --> C["16:10 after-close<br/>record · calibrate · fades · vwap · shadow · ah run · books · fp sync"]
    K --> C
    C --> V["16:20 evening (paper)<br/>read after-close news · fp ah add"]
```

The full rules are in [CLAUDE.md](../CLAUDE.md).

## Paper and live

`fp paper start --cash 1500` starts a paper account in `private/state/paper_account.json`. While it's active the
hook refuses every real order, and Claude places them with `fp paper order` instead: same plans, same guardrails,
same daily loss stop, with live Robinhood quotes for fills. Paper fills: shares are bought at the ask, options at their
limit (the mid), sells get the bid, a breakout that came back fills at its trigger, a stop gapped through fills at the
bid. The paper account syncs through your private repo, so every machine sees the same one: `fp paper` pulls before
changing it, and refuses while another machine holds the session lock, so two copies never conflict. Ending paper trading
is your call: tell Claude, or set `"active": false` in `private/state/paper_account.json` yourself.

To start the paper run over with a different amount, run `fp paper start --cash 10000 --restart` yourself (Claude
doesn't). It refuses while the account holds a position or an open order. The old run's start, final value and
number of closed trades stay in the file under `previous`, and the daily loss baseline and the drawdown peak start
again from the new cash.

## Replaying the past

`fp replay` is run by hand, never by a cycle. Use a second copy of the repo, so the folder the bot trades from stays as it
is, and copy your `.env` (the news keys) into it:

```sh
git clone https://github.com/chasechipres/fine-print fine-print-replay && cp fine-print/.env fine-print-replay/
cd fine-print-replay && uv sync
uv run fp replay steady                         # needs no download
nohup uv run fp replay fetch > fetch.log 2>&1 & # follow it with: tail -f fetch.log
uv run fp replay bounce                         # once fetch.log ends with the counts
```

- **Time:** an estimate, not yet measured: 2 to 4 hours for `fetch`, up to 6,000 requests and 0.5 to 1 GB downloaded, of
  which about 100 MB is kept in `replay-data/`. Every step is saved, so running it again goes on where it stopped.
- **Limits:** it asks for 100 answers a minute at most, half of what Alpaca's free plan allows and far below the SEC's 10 a
  second. It uses the same keys as the bot, so it stops by itself on weekdays from 8:30 to 17:30 ET.
- **Results** go to the screen and to `replay-data/results.jsonl`. `--final` opens the years kept aside, once.
- **More failed companies:** if the verdict says the failures are missing, a list of delisted tickers can be added with
  `fp replay fetch --listing delisted.csv --data replay-data-2`. Alpha Vantage offers one (`LISTING_STATUS`,
  `state=delisted`) with an API key you'd sign up for yourself.

What the verdicts mean is in [Strategy](strategy.md#replaying-the-past).

## Using more than one machine

Any mix of Windows, Mac and Linux works. Code and rules come from this repo (`git pull`); your data from your
private repo (`fp sync`). Needs the GitHub-synced private folder (`fp init --github`) on your first machine.

**Add a machine** (after installing the tools from [Setup](setup.md#install)):

```sh
gh auth login --web --git-protocol https && gh auth setup-git
gh repo clone chasechipres/fine-print && cd fine-print
claude                                     # then /setup: it finds your private repo and clones it
```

**Start every session with this** (from the repo folder; Windows needs PowerShell 7, `pwsh`, for `&&`):

```sh
git switch main && git pull --ff-only && uv sync && uv run fp sync --pull && claude
```

It gets the latest code, rules, dependencies and your plans, ledger, paper account and lock before Claude loads,
and doesn't start Claude if any step fails. Save it as a shell alias or your terminal's startup command.

**Hand off mid-day** (on the machine that ran the day; the evening's last exit check does this for you):

```sh
uv run fp lock release && uv run fp sync -m "handoff"
```

- **One machine trades at a time.** The pre-market cycle takes `private/state/session.lock` and syncs it, and
  that machine's exit checks keep it fresh (`fp lock refresh`); another machine places no new entries, and
  doesn't touch the paper account, while it's under 3 hours old. Exits are never blocked. Close the old session
  so both don't run exit checks.
- **Shared caps.** The order ledger syncs, so daily limits count orders from every machine (rows hold only time,
  symbol, side, cost and order id).
- **Shared plans, reads and paper account.** Exit plans, today's reads and `state/paper_account.json` sync too.
  A private folder made before the paper account synced gets it added to its `.gitignore` allow-list by its next
  `fp sync`. So do the logs in `private/logs/`, all but the watcher's own (`monitor.jsonl`).
- **Local on purpose:** `private/state/account.json` (account values), so each machine keeps its own drawdown peak,
  and `private/state/site_sent.json` (which fills `fp sync` has published; a resend is stored once anyway).
- **Time zones:** cron uses each machine's clock. If they differ, say so in `private/CLAUDE.md`.

## Track your performance

| Where | What |
|---|---|
| `private/README.md` | **Track record:** account (or paper) value, win rate, realized P/L, each closed trade, results by confidence and type |
| `private/logs/journal.jsonl` | every decision (trade, skip, exit) with its thesis, confidence and the read it cites |
| `private/reads/` | every read: what Claude found, the quotes, the scores |
| `private/logs/fades.jsonl` | fade tracking: a simulated same-day short on each read's day, for the weekly review |
| `private/logs/afterhours.jsonl` | the after-hours entry test: evening candidates and their simulated entries |
| `private/logs/vwap.jsonl` | the VWAP second entry: each passing read with no 9:30 breakout and its simulated entry back above VWAP |
| `private/logs/shadow.jsonl` | shadow trades: each day's top five reads, bought at the open in simulation, tagged passed or rejected and why |
| `private/logs/outcomes.jsonl` | what every read's stock did next: its return to that close, the next one and the fifth, less SPY's, and the 9:30 breakout replayed |
| `private/logs/books.jsonl` | the strategy books: one row per book per day with its value, positions, buys and sells (simulated) |
| `private/logs/drops.jsonl` | each day's big drops and whether any news explains them, the calls the bounce book trades |
| `private/logs/gamma.jsonl` | SPY's net dealer gamma after each close, the sign the gamma book trades on |
| `private/logs/options.jsonl` | each pick's option choice: the implied and expected moves, a call, a spread or none, and why |
| `private/logs/liquidity.jsonl` | each liquidity skip, one row per failed check, and each warning (a quote with no time): the contract, the leg, the check (spread, open interest, quote age), the value, the limit and a readable line |
| `private/logs/graveyard.jsonl` | rejected and retired setups and ideas, each with the rule or test that did it and why, plus revives |
| `private/logs/winprob.jsonl` | the win-chance log (paper): each shortlisted pick's forecast chance of a win and its reason, scored from the journal |
| `private/notes/reviews/` | weekly review: P/L, calibration, what the gate missed, rule changes Claude proposes |

Only exits logged with a P/L count, so skipped ideas and open positions can't inflate the record. Refresh it any
time with `uv run fp record --readme --account-value 1000`, or ask Claude "how am I doing this week?"

## Troubleshooting

| Symptom | Fix |
|---|---|
| Every order is denied: "private/guardrails.toml is missing" | Set up your private folder: `/setup` (or `uv run fp init`). |
| Every order is denied: "paper trading is on" | Working as intended while you paper trade; place orders with `fp paper order`. |
| `fp sync` says "pull failed" | Two machines changed the same private file. Resolve it in `private/` by hand (ask Claude to explain the conflict, not to merge `state/`). |
| Every Robinhood call says "guardrail hook failed to run" | The venv is missing: run `uv sync` in the repo folder. |
| `fp news` reports `filings_error` or `news_error` | A key is missing or wrong; the error names which ([News and filings](setup.md#news-and-filings)). |
| `uv: command not found` (Windows) | Restart the terminal after installing, then restart `claude`. |
| Claude says the rules changed and asks for a restart | Exit `claude`, run the session-start command, start it again. Open positions stay protected meanwhile. |
| `robinhood-trading` isn't in `/mcp` | Start `claude` from inside the repo folder; the server is defined in `.mcp.json`. |
| `/mcp` shows "Needs authentication" | `/mcp` → robinhood-trading → Authenticate. |
| An order is denied | Read the reason: it names the limit. Change `private/guardrails.toml` yourself if the limit is wrong. |
