# Strategy: stocks in play, read closely

How a trade is found, why an LLM belongs in it, and how you'll know whether it works. The rules Claude follows
are in [CLAUDE.md](../CLAUDE.md); the entry rules themselves are code, in `fineprint/gate.py`.

- [The idea](#the-idea) · [What Claude reads](#what-claude-reads) · [From read to order](#from-read-to-order)
  · [Exits](#exits) · [How it's measured](#how-its-measured) · [The strategy books](#the-strategy-books)
  · [Replaying the past](#replaying-the-past)
  · [What can still go wrong](#what-can-still-go-wrong)

## The idea

On a normal day most stocks drift with the market. A **stock in play** has its own story: earnings, a guidance
change, a contract, an approval. It gaps at the open on heavy volume, and the buyers behind it (funds
repositioning after real news) don't finish in one minute, so its moves follow through more often than a random
stock's. That's the effect a simple opening-range breakout trades.

On a scanner, every gapper looks the same. The difference is in the fine print:

| Gapper | Catalyst | The read |
|---|---|---|
| A +9% | raised full-year guidance 12%, the beat came from operations | real and new: trade the breakout |
| B +11% | a "strategic partnership" press release with no dollar figure | promotion: skip |
| C −8% | a downgrade repeating a concern known for a month | stale: skip (longs only) |
| D +15% | a buyout at a fixed price | pinned: no room to move, skip |

A day trader reads these for twenty minutes before the open. Claude reads all of them the same way every day,
which is the only edge it brings: reading, not speed or prediction. It never competes with fast feeds; the trade
itself waits for the open and is mechanical.

## What Claude reads

| Source | How | For |
|---|---|---|
| The gappers | Robinhood's scanner (`preview_scan`), at 9:00 ET | the candidates: gap ≥ 4%, price ≥ $5, market cap ≥ $300M (checked with `get_equity_fundamentals` when the scanner leaves it blank), liquid, the gap confirmed by a live quote; every match read off the scanner's pages (200 rows each, `fp scan`); the 15 most active this morning relative to a normal day (`fp rank`) |
| Today's reporters | Robinhood's earnings calendar | earnings catalysts |
| Same-day filings | `fp news` → SEC EDGAR (8-K and its press-release exhibit, Form 4, offerings) | the primary document behind the move |
| Headlines | `fp news` → Alpaca's news API (Benzinga) | moves with no filing: analyst actions, partnerships, sector news |
| Older filings | Robinhood's filing tools | context: last quarter's guidance, risk factors |
| Past 1-minute bars | `fp fades`, `fp vwap` → Alpaca's consolidated (SIP) bars, Yahoo when the keys aren't set | fade tracking, the VWAP second entry |
| Past 5-minute bars, every session | `fp ah` → Alpaca's consolidated (SIP) bars | the after-hours entry test |

A second scan adds large caps ($10B or more) gapping 2% or more, up to 5 a day, since options-only needs the
liquid option markets that big companies have. On a broad rally that scan can match hundreds of names (369 on
2026-12-17), so it's paged by price until every match is in, and the cycle summary counts the names it dropped by
reason: blocked, a leveraged or inverse fund, already in the first scan, a stale gap, under the cap floor, no market
cap, ranked out, or failed at the gate. Of two share classes of one company, only the more active one is read.
`fp opt` checks liquidity on every leg it would trade and skips when a check fails: the at-the-money call's spread over 10% of its mid (20% for a debit spread's short call), open interest under 100 or
missing, or a quote more than 120 seconds old. A quote with no time isn't a skip: the pick goes on with a
warning. A thin short call takes only the spread off the table. Each failed check, and each warning, is one line
in `private/logs/liquidity.jsonl`: the contract, the check, the value and the limit.

Each candidate gets one **read**, a fixed form saved with `fp read add`: the catalyst type, whether it's new, its
materiality (1-5, with a written rubric), whether the gap is smaller than, about right for, or bigger than the
news, red flags (dilution, going concern, a pending offering, promotion), the exact quotes behind each field, and
a confidence. A second pass argues the other side: it can break the read (no trade) or mark it weakened (kept
for calibration), never raise it. Every field must come from a quote; a fact the sources don't state is `null`,
never a guess.

## From read to order

1. **Gate** (`fp gate`): the catalyst is earnings, guidance, a contract with a dollar figure, an approval or a
   product; it's new; materiality is at least 4; the challenge pass didn't break the read; the stock
   gapped up at least 4%; the gap fits or understates the news; no red flags; confidence at least 0.5. Any FAIL
   is a skip, journaled with the read it cites. **The earnings path:** an earnings read needs only materiality 3
   when the gap is 8% or more; every other check still applies (an operational or mixed beat, a gap that fits or
   understates the news).
   **The large-cap path:** a company worth $10B or more is in play from a gap of 2%: big companies move less on
   the same news, and theirs are the option markets tight enough to trade. A second scan adds up to 5 of them a
   day; every other check still applies.
2. **Shortlist:** at most 3 a day (the hook's daily cap), ranked by materiality, then how much the gap
   understates the news.
3. **The opening range:** the first 5 minutes' high and low. `fp orb` turns them into levels on the stock: a
   breakout trigger a cent above the high (and a limit a tenth of the range higher: past it, the entry is
   missed), a stop at the low, and a target at 2R.
4. **Preflight and plan:** `fp preflight` checks the account-level rules (blocked symbols, reward:risk ≥ 1.5,
   earnings, open risk, sector, revenge trades, the daily count); the exit plan is on file before the order, or
   the hook refuses it.
5. **The breakout** wakes Claude: the watcher sees the stock cross its trigger. A plan whose breakout hasn't
   triggered by 10:30 ET is off.
6. **The option** (`fp opt`): options only, no shares. The read's expected move (how far the news justifies the
   stock moving by the exit, written before Claude looks at the chain) is set against the move the option price
   implies (the at-the-money call's IV over one trading day). When the read expects more and the call's expected
   gain beats its bid/ask spread and a day of decay, it buys the call; otherwise a call debit spread (long that
   call, short the strike near the expected move), when that clears both legs' spreads; otherwise nothing. The
   expiry is the nearest at least 3 days out (no 0DTE). Size: about **5% of the account** lost if the stock
   hits the stop, and never more debit than the hook's option limit; the most a position can lose is its debit.
   The limit is the mid; one that doesn't fill is re-priced once, then dropped.

## Exits

- the stop is the range's low on the stock: the watcher sees it and Claude sells the option at its bid (options
  have no resting stop; the debit is the most it can lose)
- the stop moves to breakeven at 1R; the 2R target sells it all
- everything is sold by **15:50 ET** the same day: overnight holds aren't part of this strategy yet
- the watcher (`fp monitor`) polls prices with no model in it and wakes Claude only when a level is crossed

## How it's measured

The weekly review asks one question above all: **do the reads predict anything?** `fp calibrate` lines every
read up with the P/L of the trade that cited it: do materiality 5s beat 4s, does a gap that understates the news
beat one that fits, which catalysts work, whether reads the challenge weakened do worse than ones it left
standing, and whether a gap that formed overnight (by 4 AM ET, in the after-hours or the 23/5 overnight session)
behaves differently from one that formed in the morning pre-market. Every read also logs the stock's trend from
its daily bars before the read's day (`trend`: ATR(14), ATR as % of the close, and ADX(14) with +DI/-DI), measured
by code when `fp read add` saves it, so `fp calibrate` (`by_adx`) and `fp quant --by-trend` can show whether
trending stocks (ADX 25 and up) did better than flat ones, and how results vary with the stock's daily range, the
input a volatility-based size would use. It's logging only: no gate, size or exit reads it, and a failed lookup is
saved as `missing`, never a refused read. After about 30 trades:

- **If the scores separate winners from losers,** the reads add an edge: tighten the gate toward the best scores.
- **If they don't,** the reads aren't adding anything and the strategy is just the breakout rule. Then the
  question is whether that rule alone is worth keeping, and the review says so plainly.

Skipped reads count too: a sample of the stocks the gate passed over is checked against their day, so the review
sees what the gate missed as well as what it caught.

**Outcomes** (measurement only) answer that question without waiting for trades. `fp outcomes` logs what every read's
stock did from the 9:30 open to that close, the next one and the fifth, less SPY's move, and replays the 9:30 breakout on
every read, not only the ones that passed. `fp outcomes --summary` compares each group of reads with the other gappers.
One question was fixed before the first result: over five sessions, do reads that pass the drift rule (the gate, with
materiality 3) beat the rest? It passes if the 95% interval of the difference, drawn by whole days, stays above zero and
those reads made money after 0.25% a side; there's no verdict before 150 reads over 20 days with 30 of them passing. The
rule was written after some of December's results were known, so the same question is asked again on reads from
2026-12-28 on, and that answer is the one to act on. The other lines are a look around: with that many, one or two look
good by luck. Each read also stores which version of the gate was in force (`rules`).

**Fade tracking** asks the opposite question, without trading it: do gaps the read scores `over` (bigger than
the news) fade? `fp fades` simulates a mechanical same-day short on every read's day, the mirror of the
breakout: entry on the first 1-minute close below the opening range by 10:30 ET, a stop at the range's high, a
2R target, out by 15:50 ET. `fits` reads are the control group. It places no orders; a short side gets built
only if about 30 samples show `over` gaps fading better than the rest. `avg_r_net` takes 0.25% of slippage off each fill;
the fee to borrow the shares isn't counted.

**The after-hours entry test** (paper only) asks whether news that comes out after the close is better traded that
evening than at the next open. An evening cycle at 16:20 ET finds it (today's after-close reporters, and a scan of
stocks up 4% or more after hours: the last trade against today's close, not the day's whole move), reads it and
saves the read under the next trading day; a read that passes the gate is logged with `fp ah add` before the entry
window. `fp ah run` then simulates the entry from 5-minute bars: the 16:00-16:30 ET range, entry on the first
5-minute close above its high by 19:55, a stop at the range low (on 5-minute closes overnight and in the
pre-market, on any touch from 9:30), a 2R target, out by 15:50 ET on the read day, sized like the 9:30 entry.
Results are shown raw and with 0.5% of slippage on each fill outside the regular session. It places no orders (the
trading window stays the regular session); `fp ah summary` sets it next to the 9:30 trades on the same reads.

**The VWAP second entry** (measurement only) asks whether a read that passed the gate but never broke out by
10:30 is worth a second try. `fp vwap` simulates it from the day's bars: the first 5-minute close back above the
session's VWAP after a close below it, 9:45-11:30 ET, entry at the next bar's open, a stop at the day's low so
far, a 2R target, out by 15:50 ET. Reads whose 9:30 entry triggered are counted as breakouts, not cases. It places
no orders and changes nothing about the 9:30 entry; `fp vwap --summary` shows the running count and R, raw and
with 0.25% of slippage on each fill. Judge it after about 20 entries.

**Shadow trades** (measurement only) keep the record growing on days the breakout never fires: a read can pass
every check and still not trade because the stock never crosses its trigger. Every trading day `fp shadow` takes
the day's reads, ranks them like the shortlist (reads that pass the gate first, then materiality, `under` before
`fits` before `over`, then confidence) and buys the top five at the 9:30 open, whatever the gate said; a day with
fewer reads takes every one it has and says how many it was short. The risk is the opening range's width (the
same risk a real breakout trade takes), so the stop is the entry minus that width, the target is 2R, and it's out
by 15:50 ET. Each pick is tagged with whether its read passed the gate, which checks rejected it (the challenge
among them, and "option" when the real cycle picked no option, liquidity skips included) and whether the real
breakout fired, so the record can be split. Results are in stock R, raw and with 0.5% of slippage on the entry and
0.25% on the exit: past option chains aren't in the bot's data, so the option a real trade would have bought can't
be priced afterwards. It places no orders and changes nothing about the real entries; `fp shadow --summary` and
`fp quant` show the record, kept apart from the paper trades.

**The strategy books** (simulated) run four other ideas beside the breakout: [below](#the-strategy-books).

**The win-chance log** (paper only) asks whether Claude's own sense of a trade is worth anything. Before the
open, each shortlisted pick gets a written chance that it wins if it fills, with a one-line reason
(`fp winprob add`), saved once and never revised. When the trade closes, the journal's P/L settles it, and
`fp winprob summary` keeps a Brier score (the mean of (p - outcome)², where 0.25 is what always saying 50% scores)
and a calibration table by bucket. It changes nothing about the shortlist, entries, sizing or exits; judge it
after about 30 closed forecasts.

**The graveyard and the kill switches** are there so the bot can't fool itself and stays cheap while it learns.
Every setup or idea that is turned down or stopped goes to `private/logs/graveyard.jsonl` with the rule or test
that did it and why (`fp graveyard add`), and an idea is checked there before it's tested or proposed again
(`fp graveyard check`): a dead idea retested later looks new and gets a second, luckier chance. Candidate trades
the gate fails are already in the journal as skips, so the graveyard holds the setups and ideas, not each trade.
Two paper-only stops cap what a bad week or a broken setup can cost. The weekly loss stop: once the paper account
is 8% below its first value of the week (two full-risk losses), no new entries until Monday. The setup drawdown
stop: a setup (a thesis tag such as `[inplay]`) stops once its paper drawdown is deeper than the worst its test or replay showed, and is
retired to the graveyard until you revive it (`fp graveyard revive`). No test of enough trades exists for
`[inplay]` yet, so until one is recorded in `[setup_test_drawdown]` it stops at 15% of the paper start. Replays
over days the model may have seen in training look better than the live result will, which is why only forward
paper trades count toward the stop and why a short replay's worst drawdown makes a poor limit.

**The quant checks** (`fp quant`, read-only) ask whether a setup's paper record is more than luck, with five
tests run in code on its closed paper trades. Every number is in R, the P/L per $1 of premium (the most a long call
or debit spread can lose), after an assumed round-trip cost (`--cost-pct`, 3% of the premium: paper fills already
cross the spread on market and stop exits, but a limit entry can fill at the mid, which a real one often won't).

| Check | Computes | Passes if |
|---|---|---|
| Luck | where the setup's total ranks among 10,000 simulated traders with no edge and the same volatility | above 95% of them |
| Tries | the t-stat the best of N no-edge ideas reaches 95% of the time, Φ⁻¹(0.95^(1/N)), with N every idea tried: graveyard setups, tagged setups, shadow tests, plus `--extra-tries` | its t-stat beats that bar |
| Edge | win rate, average win and loss, and what one trade earns after costs | above zero |
| Size | 10,000 runs of 1,000 trades drawn from its own results, at 1%, 2% and 5% risk: the median result and the 95% worst drawdown | at the bot's 5% risk, that drawdown stays inside the drawdown pause |
| Sealed test | the forward paper total, never a replay of past days | above zero, and the same sign as the earlier test (`--before inplay=57`) |

The rules were built on replays, and replays leak (a model reading an old day may remember how it ended), so the
forward paper trades are the sealed data; `--since` seals from a later date, such as the last rule change. A setup
under 100 closed trades shows its numbers but no pass ("too few"), and the report ends with one table per setup:
check, result, why. Simulations use fixed seeds, so the same data gives the same report. `--by-trend` adds a
breakdown of every closed trade by the ADX and ATR % logged on the read it cited (a table, not a check). It writes
nothing and changes no trade, size or limit.

**The option choice** is logged for every pick (`fp opt summary`): the expected and implied moves, the choice
and why, and the trade's result from the journal. After about 30 closed trades it answers the question options
add: do picks where the read expected more than the price implied pay better than the rest?

## The strategy books

The breakout is out by 15:50 and competes with fast money on the day's most watched stocks, where a net edge is hard to
find: a [replication](https://www.mql5.com/en/blogs/post/776235) of the opening-range breakout on five indices (2015 to
2026) made +0.05 to +0.13R a trade before costs and about nothing after them. The books test ideas whose edge should
last longer than a morning, all at once, on simulated money (`fineprint/books.py`; no orders, and the gate, the breakout
and the hook don't read them).

| Book | The evidence for it | The evidence against |
|---|---|---|
| drift | Stocks keep moving the way the earnings call's text points: a 2.9% gap between the best and worst fifth after a quarter, 8% after a year, 2010 to 2019 ([PEAD.txt](https://www.philadelphiafed.org/-/media/FRBP/Assets/working-papers/2021/wp21-07.pdf)). Drift on news text lasts for months ([The Inefficient Pricing of News](https://fbe.unimelb.edu.au/__data/assets/pdf_file/0005/5620136/The-Inefficient-Pricing-of-News.pdf)) | Before costs, and half of it is on the short side. The one-day version of the trade [has faded fast](https://arxiv.org/abs/2304.07619) as more people use models for it |
| bounce | After a 10% drop with no analyst report to explain it, stocks made back about 7% more than expected over 20 days, against 0.7% when there was one ([Savor 2012](https://repository.upenn.edu/handle/20.500.14332/34495)) | Costs aren't counted, it's weaker in bigger stocks, and a drop with no news can be news nobody has found yet |
| gamma | SPX's last half hour follows the rest of the day when dealers are short gamma (t-stat 4.8) and doesn't when they're long (1.0) ([Baltussen and others, 2021](https://academicweb.nd.edu/~zda/intramom.pdf)) | The data ends in May 2020, before same-day options took over. The edge is a few hundredths of a percent a day |
| steady | Volatility is easier to forecast than returns, and holding less when it's high cut the S&P 500's worst fall from 57% to 36% (our check, 1999 to 2018) | [It often fails to beat plain holding](https://alphaarchitect.com/does-portfolio-timing-based-on-volatility-signals-outperform-buy-and-hold/) once the rule has to be set in advance |

**The rules**, fixed before the first day:

- **Same start, same money.** Every book starts on the first day `fp books run` logs, with $10,000. No backfill.
- **drift:** every check of the gate except materiality, which needs 3 instead of 4. **bounce:** down 10% or more in a
  day, with `fp books drop --news none`. Both buy at the first close after the call was saved, a twentieth of the book
  each, at most 3 a day, and sell at the close 20 sessions later. There's no stop: the size limits the loss.
- **gamma:** `fp books gamma` measures SPY's net dealer gamma after the close, from Yahoo's option chain. If it's
  negative, the next session's trade goes in at 15:31 ET in the day's direction, long or short, and out at the close.
- **steady:** SPY sized to 10% yearly volatility, from the 20 sessions ending the day before, never above 100%.
- **Costs:** 0.25% a side on stocks and 0.01% on SPY. Prices are adjusted for splits and dividends. Idle cash earns
  nothing.
- **Controls:** each idea's rejects trade the same way in a control book. If Claude's picks don't beat its rejects, the
  reading adds nothing, whatever the book made.

**Reading the result** (`fp books summary`): the alpha is what's left of a book's daily return after the part SPY
explains, so a book can't look good just by holding stocks in a rally. It gives no verdict before 60 sessions, and then
the alpha's t-stat has to beat 2.23, the bar for the best of four no-edge ideas. Even a good strategy can take a year or
more to clear it, so the picks against their controls, trade by trade, are the earlier sign. `fp quant` counts the four
books among the ideas tried.

**Left out:** buying when the VIX is above 30 (between 1999 and 2018 that's 478 days but only 10 separate spells, and
half of them lost money over the next year), selling puts (Cboe's
[PutWrite index](https://cdn.cboe.com/resources/indices/factsheet/CboeGlobalIndices_PUT-Index.pdf) made 7.0% a year
since 2007 against the S&P 500's 10.6%), prediction-market arbitrage (a speed race where the
[average player loses the fees](https://www.bitquery.io/investigations/polymarket-five-minute-casino)), and showing a
model price charts (no forward record found).

## Replaying the past

The live books need months for a verdict. `fp replay` asks a smaller question sooner: would steady or bounce have failed on
past prices? It runs the live books' own functions, so rules, sizes and costs are the same (`fineprint/replay.py`; no orders,
and nothing the live books read). The rules below were written before any result.

| | steady | bounce |
|---|---|---|
| Prices | SPY, Yahoo | US stocks with their failures, Alpaca's free history from 2016 |
| Judged on | 1993 to 2018 | drops from March 2016 to November 2022 |
| Kept aside | 2019 on | 2023 on |
| **Fail** | no alpha against SPY | the book has no alpha, or its drops don't beat SPY after costs, or they don't beat the drops news explains |
| **Pass** | alpha with a t-stat above 2.23, the live books' bar, and a smaller worst fall than SPY held at the same average weight | alpha with a t-stat above 2.23, a gap to the explained drops whose 95% interval is above 0, and still ahead of SPY if every stock that stopped trading had lost 55% more |

Anything in between is "not shown". The years kept aside are opened once (`--final`), and not after a fail. A fail drops the
idea; a pass only earns it its live test.

**The news check is a stand-in.** Live, Claude reads the filings, headlines and a web search. A model asked about 2019 today
may know how it ended, so the replay goes by rule: a drop is explained when a headline is tagged with 3 tickers or fewer and
isn't only about the price, when the company filed an 8-K, a quarterly report, an offering or the like since the session
before (earnings come as an 8-K), or when SPY fell 3% that day. It misses sector news and anything only a web search finds,
so some "unexplained" drops did have a reason, which pulls the two groups together. If bounce fails only on the gap between
them, the rough check adds nothing; Claude's may.

**What flatters it, and what's done about it:**

- **Dead companies.** Most free price sources leave them out, and a strategy that buys what fell looks best without them.
  About [half of the common stocks](https://github.com/mgh3326/auto_trader/pull/2245) listed at some time since 2016 are gone.
  The replay asks Alpaca for its inactive tickers too, but nothing says that list is complete, and a dead
  company whose ticker another one uses today is missed. So it prints the share of drops
  in stocks now gone and gives no verdict below 25%, shows the result without them (the gap is the size of the problem), and
  repeats the average with 55% more lost by every stock that stopped trading mid-hold, the correction
  [Shumway and Warther](https://ideas.repec.org/a/bla/jfinan/v54y1999i6p2361-2379.html) found for failed Nasdaq stocks.
- **Size.** Free data has no past market values, so $5 million traded a day stands in for the live scan's $300 million floor.
- **Fills.** Every trade gets the closing price for 0.25% a side, which may be too kind to a stock in free fall.
- **What we already knew.** Steady's idea had been tried on 1999 to 2018 before it was picked. Its first six years and the
  years kept aside are the only new ones. The edge it could have is small, so expect a fail or "not shown", not a pass.

**Not replayed:** drift, because its choices are Claude's reading, and gamma, because past option chains cost money.

## What can still go wrong

- **Small edges, real costs.** Fast-moving names slip on fills; the paper engine fills sells at
  the bid, but an option buy fills at its limit, which is the mid, and a real one often won't. `fp paper costs` shows
  each closed position's P/L at the ask and the bid beside its paper P/L, the spread it paid and how long the exit took.
- **Option costs.** Catalyst names carry high IV and wide quotes: the spread and the premium are real costs that
  shares don't have, and the expected move is Claude's own estimate. `fp opt` counts the whole spread and a day of
  decay against every trade and skips what doesn't clear them; the summary shows whether the estimates hold up.
- **Correlation.** Three longs on one morning are partly one market bet; the shortlist is capped and every
  trade's thesis notes the market at entry, so the review can test a market filter before anyone adds one.
- **Data gaps.** Same-day filings can lag on Robinhood; `fp news` reads EDGAR directly, and a missing source is
  reported, not guessed around. A move with no findable catalyst is `none_found`, which the gate refuses.
- **The morning has to happen.** A missed pre-market cycle means no trades that day, not worse trades: nothing is
  entered without a read saved that morning.
- **Usage.** Reading 15 names a day uses Claude tokens; the weekly review tracks it, and the challenge pass can
  run on a smaller model.
