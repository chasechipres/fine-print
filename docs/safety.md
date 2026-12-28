# Guardrails, exits and taxes

What stops a bad order, how every position gets out, and the wash-sale traps. This is an overview: the rules
Claude actually follows are in [CLAUDE.md](../CLAUDE.md), and the limits in your `private/guardrails.toml`.

- [Guardrails](#guardrails) · [Exits](#exits) · [Wash sales and taxes](#wash-sales-and-taxes)
  · [Your own stocks](#your-own-stocks)

## Guardrails

```mermaid
flowchart TD
    T[Robinhood tool call] --> Q{Which tool?}
    Q -->|get_*, search, review_*, cancel_*,<br/>watchlists, alerts, scans| OK[Allow]
    Q -->|exercise_option| ASK[Ask you]
    Q -->|place_option_order, place_crypto_order,<br/>unknown tools| NO[Deny]
    Q -->|place_equity_order| B{Blocked symbol?}
    B -->|yes| NO
    B -->|no| W{"Regular session?<br/>entries in the last hour<br/>exits until the close"}
    W -->|no| NO
    W -->|yes| E{Exit?}
    E -->|yes| OK
    E -->|no| L{"Within limits?<br/>Not your own stock?<br/>Exit plan on file?"}
    L -->|no| NO
    L -->|yes| OK
```

**Why it works:** it fails closed. An order it can't parse, a symbol it can't resolve, or a missing account
value is a denial, and exits pass every limit so a limit can never trap you in a position.

**Trading window:** orders go in only during the regular session: entries from 60 to 5 minutes before the close (15:00-15:55 ET),
exits until the close. NYSE holidays and 13:00 closes are known (`fineprint/sessions.py`). Anything else is refused, including
`market_hours` `extended_hours` or `all_day_hours`. Cancels always pass. The paper account applies the same window.

**The strategy's own limits** (size, positions, price, volume, spread, a second price source) come on top, in
[Strategy](strategy.md#buying).

Defaults from
`templates/private/guardrails.toml`, as a share of the account's value (yours are in `private/guardrails.toml`;
every limit there is commented). The hook records the value whenever Claude calls `get_portfolio` and refuses
entries until it has today's:

| Limit | Value |
|---|---|
| Stock order | ≤ 75% of the account, limit orders (or a dollar-amount market buy) |
| Per day | ≤ 3 new positions, ≤ 100% of the account deployed (an entry Robinhood reports cancelled or rejected unfilled stops counting once Claude reads its order state; a partial fill counts what filled) |
| Daily loss stop | no new entries once the account is 20% below its first `get_portfolio` value of the day (`max_daily_loss_pct`); exits always pass |
| Drawdown pause | no new entries once the account is 30% below its highest recorded value (`max_drawdown_pct`); you resume it with `fp peak reset` |
| Weekly loss stop | paper only: no new entries until Monday once the paper account is 8% below its first value of the week (`max_weekly_loss_pct`); it lifts by itself |
| Setup drawdown stop | paper only: a setup (a thesis tag like `[fine-print]`) stops taking entries once its paper drawdown is deeper than its test's worst (`[setup_test_drawdown]`), or 15% of the paper start with no test recorded (`max_setup_drawdown_pct`); it goes to the graveyard, and you bring it back with `fp graveyard revive` |
| Blocked both ways | nothing by default; the template has commented-out examples (index funds you also buy elsewhere, stocks you hold elsewhere) |

Claude can't edit `private/state/`: it's on its deny list, and only `fp` commands change it. Editing the hook
code (`fineprint/hook.py`, `guardrails.py`, `dailyloss.py`, `exits.py`, `paths.py`,
`strategy.py`, `paper.py`, `setupstop.py`, `mine.py`), your limits
(`private/guardrails.toml`) or `.claude/settings.json` asks you first: read the diff and approve it only when
you asked for that change. So does starting the paper account over (`fp paper start`). A force-push asks first too (for cleaning up a branch); GitHub still refuses any
force-push to `main`.

The deciding agents are fenced in too: a hook lets them run only `fp facts`, `fp decide` and `fp news --text`, so neither can look up
the other's answers. That guards the test, not the money.

## Exits

```mermaid
flowchart LR
    A["Before the buy<br/><b>a plan on file</b><br/>stop, 20 days, earnings"] --> B["With the buy<br/><b>a resting stop</b><br/>25% below"]
    B --> C["After each close<br/><b>the stop moves up</b><br/>never down"]
    C --> D["Each afternoon<br/><b>fp exits + the reviewer</b><br/>STOP_HIT · HOLD_DONE · EARNINGS_SOON"]
```

Nothing opens without an exit plan, and the stop order goes in with the buy. The rules are in
[Strategy](strategy.md#stops-and-selling). If no session is running, a stop that's hit is filled by the next run at the price it
would have had, and a sale that was due happens a day late.

## Wash sales and taxes

Not tax advice. Robinhood's 1099 doesn't see buys in your other accounts: a loss on SPY within 30 days of a VOO
buy in a 401k may be permanently disallowed, so block those funds. Every losing sale the bot makes is logged by itself, and the
bot doesn't buy that stock back for 30 days. `fp wash list --all` is the record to check at tax time.

**Block the lookalikes too.** The hook matches exact symbols, so a block on one ticker doesn't cover funds that
track the same thing. When you block a fund or stock, list its other share classes and issuers and the
leveraged and inverse funds on it in the same entry. Whether a leveraged fund is "substantially identical" is
unsettled, and blocking them also closes a side door into exposure you've ruled out. For example:

| Blocking | Also block |
|---|---|
| An S&P 500 fund (SPY, VOO, IVV, SPLG, SPYM) | SSO, UPRO, SPXL (2-3x long); SH, SDS, SPXU, SPXS (inverse) |
| A Nasdaq-100 fund (QQQ, QQQM) | QLD, TQQQ (2-3x long); PSQ, QID, SQQQ (inverse) |
| A single stock | Its single-stock leveraged ETFs (Defiance, Tradr, Leverage Shares, GraniteShares and others list 2x long and short funds on popular names) |

Single-stock funds launch often, so check again when you add a block (search "2x &lt;ticker&gt; ETF").

## Your own stocks

If you sell a stock at a loss and the bot buys it within 30 days, before or after, your loss is washed. So the bot doesn't buy:

| Stock | Until |
|---|---|
| one you hold, in any account | you've sold it all |
| one you sold | 30 days after the sale, unless it's known to have been a gain. An IRA sale doesn't count: its loss isn't deductible |
| one the bot sold at a loss | 30 days after the sale |

- **A leveraged fund counts as the stock behind it,** and two share classes of one company count as the same stock. The rules
  don't settle whether those are "substantially identical", so this takes the careful side.
- **Only buys are refused.** If you buy a stock the bot already has, the bot still sells it when its time comes, at a loss too. When
  you bought it in the 30 days before, the log notes that the loss is washed already.
- **A refused stock doesn't end the day's buying.** The finder is told what to leave out, and what gets through anyway makes room
  for the next pick.

**How the list stays current.** `private/logs/my_stocks.jsonl` holds your last full list of holdings and each buy and sale since, and
`fp mine` works the rest out, so entries end by themselves. It's a data file: every run pulls the newest one, with no restart. It
holds symbols and dates. `fp mine save` refuses amounts and account numbers.

Something has to read your trades and save them, twice each trading day: before the morning run, and just before buying opens. If you
change the run times, move both readings with them. A scheduled Claude task that can read your broker's order emails does it: it
goes back 31 days each time, so a missed day fills itself, and a trade that's already saved isn't saved twice. The form is at the
top of `save` in `fineprint/mine.py`.

**What it can't know,** and says after the close (`fp day`) when it matters:

- trades that weren't read since the last trading day. The last good list stays in use
- whether a sale was a gain, or whether any shares are left, when the email doesn't say. It assumes a loss, and that you still hold some
- splits, transfers and reinvested dividends, so save a new full list now and then. It asks after 45 days
- accounts nobody reads: another broker, a spouse, a 401k. Block those stocks in `guardrails.toml`
