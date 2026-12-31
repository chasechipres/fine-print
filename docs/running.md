# Running it

The commands, a normal day, the paper account, more than one machine, your track record, and fixes for common
problems.

- [Commands](#commands) · [A day](#a-day) · [The paper account](#the-paper-account)
  · [Using more than one machine](#using-more-than-one-machine) · [Track your performance](#track-your-performance)
  · [Troubleshooting](#troubleshooting)

## Commands

The runs start by themselves, from a [timer](cloud.md#start-the-trader). A Claude session is for questions, changes and fixes, and can be closed
at any time.

| You type | What happens |
|---|---|
| `/setup` | Sets up this machine, or checks an existing setup |
| `/trading-day` | Says how today went so far, and does a run that was missed |

The tools work on their own too:

```sh
uv run fp run                                   # do the run that's due now, start to end (what the timer calls)
uv run fp run check                             # can this machine do a run? signed in, nothing billed, a live quote
uv run fp run afternoon --rehearse              # print a run's steps, and do none of them
uv run fp summary                               # is it working? each agent against what it turned down (--all: earlier rules too)
uv run fp exits                                 # what's held, and what's due (sells it only with --sell)
uv run fp facts                                 # the reads waiting for a decision
uv run fp feed --hours 6                        # the market's news by stock, and which sources failed
uv run fp news ORCL --hours 36                  # one stock's filings and headlines
uv run fp read list                             # today's reads
uv run fp read show ORCL                        # a stock's newest read
uv run fp paper status                          # the paper account
uv run fp paper costs                           # what the fills cost
uv run fp exam run                              # test the agents on saved documents, before and after changing a prompt
uv run fp quant                                 # is the paper record more than luck?
uv run fp graveyard check NAME                  # was this idea dropped before, and why?
uv run fp graveyard setups                      # the strategy's drawdown against its stop
uv run fp mine                                  # your own stocks, which the bot doesn't buy, and why
uv run fp blocks                                # blocked symbols, your own stocks, limits, today's orders
uv run fp site status                           # closed paper trades waiting to publish (needs INGEST_TOKEN)
```

## A day

```mermaid
flowchart TD
    A["9:00 morning run<br/>finder: up to 50 stocks a day"] --> R["readers, side by side<br/>one form per stock"]
    R -->|"under 10 with real news:<br/>a wider search"| A
    R --> E["13:00 afternoon run<br/>stops hit, what's due"]
    E --> V["reviewer: keep, sell,<br/>extend, raise a stop, swap"]
    V --> S["sell<br/>fp exits · sell"]
    S --> N["what's new since this morning?<br/>finder + readers again"]
    N --> D{"decider, and a second opinion<br/>a good buy for 20 days?"}
    D -->|pass| K["logged with its reason,<br/>followed like the buys"]
    D -->|"under 2 picks, once"| M["search wider,<br/>read the closest deeper"]
    M --> D
    D -->|"still none"| W["the best pass, if it's close<br/>logged as a weak pick"]
    W --> B
    W -->|"nothing close"| C
    D -->|buy| B["the swap, then buys,<br/>in the last hour<br/>fp swap · settle · buy"]
    B --> C["16:10 record run<br/>raise stops · log the account · fp sync"]
    K --> C
```

Each agent is a Claude Code session of its own, named after its run and job: `fine-print morning finder`, and `fine-print morning reader 2` for
the second reader. To find what one did, `grep -l '"customTitle":"fine-print morning finder"' ~/.claude/projects/*fine-print/*.jsonl` on that
machine lists its conversations.

The steps are in [run.py](../fineprint/run.py). Each agent gets a time limit and one more try when it saved nothing, except the decider: when
that one can't, the second opinion decides. Every run gets the newest code and rules first, so a change on `main` is live at the next run.

**What it costs:** the agents are `claude -p` calls on your Claude plan, and count toward its limits like an open session does. If an
Anthropic API key is set on the machine, Claude Code would bill that instead, so the run stops and says so.

## The paper account

`fp paper start --cash 10000` starts a paper account in `private/state/paper_account.json`. The bot trades only there, and while it's
active the hook refuses every real order. Shares are bought at the live ask and sold at the bid. A stop fills at its level, or at the
day's open when the stock opened below it. Splits are carried over. The paper account syncs through your private repo, so every
machine sees the same one: a command that changes it pulls first, and refuses while another machine holds the session lock.

Claude never types the prices. A hook records the bid and ask of every quote Robinhood gives, in `private/state/quotes.json` on that
machine only, and an order fills at the one from the last 2 minutes or not at all. If Robinhood changes its answer so that the hook can't read it, the hook
says so, and Claude may pass the prices with `--quote` until one is read again.

To start over with a different amount, run `fp paper start --cash 10000 --restart` yourself (Claude doesn't). It refuses while the
account holds a position or an open order. The old run's start, final value and number of closed trades stay in the file under
`previous`, and the loss stops count from the new cash.

## Using more than one machine

Any mix of Windows, Mac and Linux works. Code and rules come from this repo (`git pull`); your data from your
private repo (`fp sync`). Needs the GitHub-synced private folder (`fp init --github`) on your first machine.

**Add a machine** (after installing the tools from [Setup](setup.md#install)):

```sh
gh auth login --web --git-protocol https && gh auth setup-git
gh repo clone chasechipres/fine-print && cd fine-print
claude                                     # then /setup: it finds your private repo and clones it
```

**Start a Claude session with this** (from the repo folder; Windows needs PowerShell 7, `pwsh`, for `&&`):

```sh
git switch main && git pull --ff-only && uv sync && uv run fp sync --pull && claude
```

It gets the latest code, rules, dependencies and your plans, ledger, paper account and lock before Claude loads,
and doesn't start Claude if any step fails. Save it as a shell alias or your terminal's startup command.

**Hand off mid-day** (on the machine that ran the day; the record run does this for you):

```sh
uv run fp lock release && uv run fp sync -m "handoff"
```

- **One machine trades at a time.** Each run takes `private/state/session.lock` and syncs it. Another machine doesn't touch the
  paper account while it's under 3 hours old. Stop the timer on the old one so both don't do the runs.
- **Shared caps.** The order ledger syncs, so daily limits count orders from every machine (rows hold only time,
  symbol, side, cost and order id).
- **Shared plans, reads and paper account.** Exit plans, today's reads and `state/paper_account.json` sync too.
  What another program pushes during a run, like [your trades](safety.md#your-own-stocks), is merged with the run's own work.
  A private folder made before the paper account synced gets it added to its `.gitignore` allow-list by its next
  `fp sync`. So does every log in `private/logs/`.
- **Local on purpose:** `private/state/account.json` (account values), so each machine keeps its own drawdown peak,
  and `private/state/site_sent.json` (which fills `fp sync` has published; a resend is stored once anyway).
- **Time zones:** the timer is set in New York time, so the machine's own zone doesn't matter.

## Track your performance

| Where | What |
|---|---|
| `private/README.md` | **Track record:** account (or paper) value, win rate, realized P/L, each closed trade, results by confidence and type |
| `private/logs/journal.jsonl` | every buy and sale with its reason, and the read behind it |
| `private/reads/` | every read: what the news said, the quotes, the scores |
| `private/logs/finds.jsonl` | what the finder chose and left out, with the source and the reason |
| `private/logs/control.jsonl` | 10 random stocks from each day's news, followed like the picks, to see whether the finder beats chance |
| `private/logs/research.jsonl` | when the day had too little to buy, and when the extra search was done |
| `private/logs/decisions.jsonl` | every decision, buys and passes: the case against, six judgments, the chance, the reason. `weak` marks a pass that was bought because the day had nothing better |
| `private/logs/facts.jsonl` | the facts the decider and the second opinion had in front of them |
| `private/logs/answers.jsonl` | both of their full answers, and the model each really ran on |
| `private/logs/reviews.jsonl`, `stops.jsonl` | the reviewer's daily verdicts and extensions; every stop that moved, and why |
| `private/logs/refused.jsonl` | the buys code refused, and which limit did it. `dropped` marks a pick that a check left out before the bot tried to buy it |
| `private/logs/followed.jsonl` | what every stock did 5 and 20 trading days later, less SPY |
| `private/logs/trades.jsonl` | each finished trade against a fixed stop and against just holding |
| `private/logs/account.jsonl` | the account's value each day |
| `private/logs/runs.jsonl` | each run: when it started and ended, what it did, and what failed. For an agent that saved nothing, the last thing it wrote |
| `private/logs/graveyard.jsonl` | ideas turned down or stopped, with the reason |
| `private/logs/my_stocks.jsonl`, `wash_sales.jsonl` | what you hold and sold (symbols and dates only); the bot's losing sales |
| `private/notes/reviews/` | weekly reviews, and the rule changes Claude proposes |

Every find, answer, decision and review also says which version of the rules (`rules`) and which commit (`code`) it came from.

Every document a read quotes is kept once in `private/state/sources/`, on that machine only. The read's `kept` names each file by the
fingerprint of its text, so a page that changes later can still be checked: `zcat private/state/sources/<fingerprint>.txt.gz`.

`quote_sample.jsonl` is one of Robinhood's quote answers as it came, kept once to build on. Any other file in `private/logs/` is an older record. It stays there and keeps syncing.

Only exits logged with a P/L count, so skipped ideas and open positions can't inflate the record. Refresh it any
time with `uv run fp record --readme --account-value 1000`, or ask Claude "how am I doing this week?"

## Troubleshooting

| Symptom | Fix |
|---|---|
| Every order is denied: "private/guardrails.toml is missing" | Set up your private folder: `/setup` (or `uv run fp init`). |
| Every real order is denied: "paper trading is on" | Working as intended: the bot trades only on paper. |
| `fp buy` says there's no quote from the last 2 minutes, right after Robinhood gave one | The hook couldn't read the answer: Robinhood changed its format. Nothing is bought or sold on a guess; ask Claude to fix `quotes` in `fineprint/hook.py`. The safety stops still work. |
| `fp buy` says there's no price to check the quote against | Yahoo is down or behind. It won't buy without a second price; try again before the close, or tomorrow. |
| `fp sync` says "pull failed" | Two machines changed the same private file, or a second one changed `state/` during a run. Resolve it in `private/` by hand (ask Claude to explain the conflict, not to merge `state/`). |
| Every Robinhood call says "guardrail hook failed to run" | The venv is missing: run `uv sync` in the repo folder. |
| `fp news` reports `filings_error` or `news_error` | A key is missing or wrong; the error names which ([News and filings](setup.md#news-and-filings)). |
| `uv: command not found` (Windows) | Restart the terminal after installing, then restart `claude`. |
| A run was missed or failed | `uv run fp run check`, then the last row of `private/logs/runs.jsonl`. `uv run fp run` does the one that's due. |
| Every agent fails with "Please run /login" | Claude's sign-in on that machine ended. Start `claude`, then `/login`. |
| `robinhood-trading` isn't in `/mcp` | Start `claude` from inside the repo folder; the server is defined in `.mcp.json`. |
| `/mcp` shows "Needs authentication" | `/mcp` → robinhood-trading → Authenticate. |
| An order is denied | Read the reason: it names the limit. Change `private/guardrails.toml` yourself if the limit is wrong. |
