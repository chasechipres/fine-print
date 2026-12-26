# Guardrails, exits and taxes

What stops a bad order, how every position gets out, and the wash-sale traps. This is an overview: the rules
Claude actually follows are in [CLAUDE.md](../CLAUDE.md), and the limits in your `private/guardrails.toml`.

- [Guardrails](#guardrails) · [Exits](#exits) · [Wash sales and taxes](#wash-sales-and-taxes)

## Guardrails

```mermaid
flowchart TD
    T[Robinhood tool call] --> Q{Which tool?}
    Q -->|get_*, search, review_*, cancel_*,<br/>watchlists, alerts, scans| OK[Allow]
    Q -->|exercise_option| ASK[Ask you]
    Q -->|place_crypto_order, unknown tools| NO[Deny]
    Q -->|place_equity_order<br/>place_option_order| B{Blocked symbol?}
    B -->|yes| NO
    B -->|no| W{"Regular session?<br/>entries in the last hour<br/>exits until the close"}
    W -->|no| NO
    W -->|yes| E{Exit?}
    E -->|yes| OK
    E -->|no| L{"Within limits?<br/>Exit plan on file?"}
    L -->|no| NO
    L -->|yes| OK
```

**Why it works:** it fails closed. An order it can't parse, a symbol it can't resolve, or a missing account
value is a denial, and exits pass every limit so a limit can never trap you in a position.

**Trading window:** orders go in only during the regular session: entries from 60 to 5 minutes before the close (15:00-15:55 ET),
exits until the close. NYSE holidays and 13:00 closes are known (`fineprint/sessions.py`). Anything else is refused, including
`market_hours` `extended_hours` or `all_day_hours`. Cancels always pass. The paper account applies the same window.

**Drift's own limits** (size, positions, price, volume, spread, a second price source) come on top, in
[Strategy](strategy.md#buying).

Defaults from
`templates/private/guardrails.toml`, as a share of the account's value (yours are in `private/guardrails.toml`;
every limit there is commented). The hook records the value whenever Claude calls `get_portfolio` and refuses
entries until it has today's:

| Limit | Value |
|---|---|
| Stock order | ≤ 75% of the account, limit orders (or a dollar-amount market buy) |
| Options | ≤ 8% of the account max loss per order; long calls/puts or 1:1 verticals only; ≥ 3 days to expiry |
| Per day | ≤ 3 new positions, ≤ 100% of the account deployed (an entry Robinhood reports cancelled or rejected unfilled stops counting once Claude reads its order state; a partial fill counts what filled) |
| Daily loss stop | no new entries once the account is 20% below its first `get_portfolio` value of the day (`max_daily_loss_pct`); exits always pass |
| Drawdown pause | no new entries once the account is 30% below its highest recorded value (`max_drawdown_pct`); you resume it with `fp peak reset` |
| Weekly loss stop | paper only: no new entries until Monday once the paper account is 8% below its first value of the week (`max_weekly_loss_pct`); it lifts by itself |
| Setup drawdown stop | paper only: a setup (a thesis tag like `[drift]`) stops taking entries once its paper drawdown is deeper than its test's worst (`[setup_test_drawdown]`), or 15% of the paper start with no test recorded (`max_setup_drawdown_pct`); it goes to the graveyard, and you bring it back with `fp graveyard revive` |
| Blocked both ways | nothing by default; the template has commented-out examples (index funds you also buy elsewhere, stocks you hold elsewhere) |

Claude can't edit `private/state/`: it's on its deny list, and only `fp` commands change it. Editing the hook
code (`fineprint/hook.py`, `guardrails.py`, `dailyloss.py`, `exits.py`, `paths.py`), your limits
(`private/guardrails.toml`) or `.claude/settings.json` asks you first: read the diff and approve it only when
you asked for that change. A force-push asks first too (for cleaning up a branch); GitHub still refuses any
force-push to `main`.

## Exits

```mermaid
flowchart LR
    A["Before the buy<br/><b>a plan on file</b><br/>stop, 20 days, earnings"] --> B["With the buy<br/><b>a resting stop</b><br/>25% below"]
    B --> C["After each close<br/><b>the stop moves up</b><br/>never down"]
    C --> D["Each afternoon<br/><b>fp drift exits + the reviewer</b><br/>STOP_HIT · HOLD_DONE · EARNINGS_SOON"]
```

Nothing opens without an exit plan, and the stop order goes in with the buy. The rules are in
[Strategy](strategy.md#stops-and-selling). If no session is running, a stop that's hit is filled by the next run at the price it
would have had, and a sale that was due happens a day late.

The plan engine (`fp plan`, `fp exits`) can also hold plans with a target, for shares or options you'd manage by hand. Those signal
TARGET_HIT, AT_1R (time to move the stop to breakeven), TIME_STOP and EXPIRING. Drift doesn't use them.

## Wash sales and taxes

Not tax advice. Robinhood's 1099 doesn't see buys in your other accounts: a loss on SPY within 30 days of a VOO
buy in a 401k may be permanently disallowed, so block those funds and use SPX/XSP options (Section 1256 contracts,
generally considered outside the wash-sale rules). It also misses wash sales through options on the same stock.
For those, Claude logs every losing exit with `fp wash add`; `fp blocks` shows open windows as warnings, and
`fp wash list --all` is the record to check at tax time.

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
