# Strategy

Buy shares on good company news, hold them about 20 trading days. The rules Claude follows are in [CLAUDE.md](../CLAUDE.md), the
agents' instructions in [.claude/agents](../.claude/agents), and the numbers at the top of `fineprint/strategy.py`.

- [Why it might work](#why-it-might-work) · [The agents](#the-agents) · [Where the news comes from](#where-the-news-comes-from)
  · [Buying](#buying) · [Stops and selling](#stops-and-selling) · [How it's measured](#how-its-measured)
  · [What can go wrong](#what-can-go-wrong)

## Why it might work

Prices tend to keep moving the way real news points for weeks, because investors are slow to act on it. It's one of the oldest
findings in finance, and it's called drift. The evidence is mixed, and worth knowing before trusting it:

| For | Against |
|---|---|
| Stocks whose earnings calls read best beat the ones that read worst by 2.9% over the next quarter, 2010 to 2019 ([PEAD.txt](https://www.philadelphiafed.org/-/media/FRBP/Assets/working-papers/2021/wp21-07.pdf)) | That's before costs, and half of it came from betting against the bad ones, which fine-print doesn't do |
| Drift on news text lasts for months ([The Inefficient Pricing of News](https://fbe.unimelb.edu.au/__data/assets/pdf_file/0005/5620136/The-Inefficient-Pricing-of-News.pdf)) | It's strongest in stocks few people trade: 2.43% a month there against 0.04% in the most traded ones, and costs take 70 to 100% of it (Chordia and others, 2009) |
| Reading is what a language model is good at | News that was already out tends to reverse within a week (Tetlock, 2011), and stocks that just jumped are far more likely to sell new shares (Alti and Sulaeman, 2012) |

So a good read isn't enough. The question for each stock is whether it's a good buy *for the whole hold*, after costs.

## The agents

Each is a separate Claude agent that starts fresh, and each answer is logged with its reason.

| Agent | Its question | What it can't see |
|---|---|---|
| **Finder** | which stocks have news worth reading? It logs the ones it left out too | |
| **Readers** (several at once, about 6 stocks each) | what does the news say? A fixed form, with a quote behind every fact. Code looks for each quote in its source and marks the ones it can't find | what the finder thought of the other stocks |
| **Decider** | is it a good buy now, for 20 trading days? It writes the case against first | the reader's opinions: it gets the facts, the quotes and what code measured (`fp facts`). It can open a read's own sources, and nothing else: no web search, no logs |
| **Second opinion** | the decider's question, on the same facts | the decider's answer, and all the decider can't see |
| **Reviewer** | has the reason for holding broken? At day 20: would you buy it today? | the reasoning of the agent that bought it, beyond its one-line reason and its case against |

**Two models on the same question.** The decider runs on Claude Fable 5.2, and the second opinion on the model Claude Code uses by default.
Only the decider's answer is traded. Neither can search the web, because then they'd judge different facts and the comparison would
say little: a hook refuses every command but the few they need. The question is written once, in the decider's file, and code puts it in
the second opinion's prompt word for word. Claude Code can move an agent to another model without failing it, when a limit is reached or a
request is flagged (news about drugs or security can be). So a hook logs the model each one really ran on, and when any of the
decider's work came from another model, or it gave no answer, the second opinion decides that day (`fp settle`). This needs
Claude Code 2.1.345 or later, so run `claude update` now and then. Whether Fable is
the better judge isn't known: the record is there to show it.

Splitting the work this way keeps one mistake from carrying through. It isn't known to raise returns: one test of trading agents
that argue with each other found lower risk, not more profit ([arXiv 2609.29701](https://arxiv.org/abs/2609.29701)).

The decider weighs six things: whether the news lasts, how much is priced in, earnings inside the hold, share sales and cash, the
cost of trading it, and the market and what's already held. Most of these used to be fixed cutoffs. Its answer has to agree with itself:
a buy needs a chance above 50% to beat the market after costs, and a pass 50% or less.

**A thin day means more research first.** The agents are never told that a buy is needed, because that would bend their answers. The
extra work is built into the runs instead:

1. **A wider search** when fewer than 10 stocks have news worth deciding on: the last three trading days instead of one, the stocks that
   were left out, and searches by kind of news and by sector.
2. **A second round** when the decider leaves fewer than 2 picks that code will let through: another wider search, and a reader goes
   deeper into the closest passes. The decider can leave a question for that reader. A stock is judged again only if new facts
   turned up, by an agent that starts fresh.
   A pick that was already under $5 when its facts were looked up doesn't count as one of the 2. It's still bought if it's back at $5
   or more by the time buying opens.
3. **A weak pick** when there's still nothing to buy after that, from 15:00 ET. Code refuses one until the second round's search was
   done. The pass with the highest chance is bought, at the normal size and with every check below, if that chance is **45% or
   more** and its read has no pending share sale, going-concern warning, promotion or stale news. The decider's answer stays a pass in the log, with its reason and its case against.

The afternoon run starts at 13:00 ET, two hours before buying opens, to leave time for this. One buy a day is also the pace that keeps
20 slots of 20 days in use. A weak pick costs about half a percent of a twentieth of the account in trading, and a slot for 20
days. A day when nothing comes that close, or nothing passes the checks, ends without a buy.

## Where the news comes from

`fp feed` collects the first three, less the stocks code would refuse anyway: blocked ones, yours, funds and those under $5. One failing source never stops a run, and every pick is logged with the source that
turned it up, so the record can show which ones earn their place. All are free.

| Source | What it adds |
|---|---|
| SEC 8-K live feed | what companies must report, minutes after filing |
| Alpaca's market-wide headlines | news on any stock, not only the ones that moved |
| GlobeNewswire and PR Newswire feeds | company releases at the source (only the newest 20 each) |
| Robinhood scans | stocks up 4% or more, and large companies up 2% or more, in case the news is found by its effect |
| Robinhood's earnings calendar | who reports today |
| Web search | what the lists missed |

Left out: Business Wire (no free feed we could confirm), Finnhub (its press releases cost money), FDA and Defense Department pages (no
stock symbols, and the company's own filing covers them), trading-halt feeds (terms to accept), and social media.

## Buying

A buy needs the decider's yes from today or the trading day before (or to be today's weak pick), and all of these, checked in code (`fp buy`):

| Check | Value |
|---|---|
| Size | a twentieth of the account |
| Open positions | at most 20, at most 5 in one sector |
| New positions | the daily count in your guardrails (3 by default) |
| Price | $5 or more |
| Traded a day | $5 million or more |
| Spread | 1% or less |
| Quote | Robinhood's own from the last 2 minutes, recorded by code, and within 3% of a second source's price from the last 10 minutes |
| Order | the pick with the highest chance first, unless code refused it today |
| When | the last hour, until 5 minutes before the close |
| Never | a halted or delisting stock, a blocked symbol, [a stock you hold or just sold](safety.md#your-own-stocks), one the bot sold at a loss in the last 30 days, a leveraged fund, one already held, a report before the next close unless holding through it was chosen |

It buys late in the day because the first hour after news has the widest spreads, and a day's trading shows whether the jump holds.

## Stops and selling

The stop is there for disasters, so it's wide: drift is slow, and a typical stock swings 15% in 20 days on nothing. It starts **25%
below the buy**, then follows the **highest close** up at the same distance. Once that close is **20% above the buy**, the stop sits
**15% below it**. It only moves up, after the close, and the reviewer may raise it further with a written reason, to no closer than 10% below the price. In a simple simulation
that catches almost no ordinary stocks, and about one in four of the wildest ones.

A stop rests as an order. If the stock opens below it, the sale is at that open, not at the stop. The bot sees prices from the day's
high and low, not every trade, so a stop raised today counts from tomorrow. The plan keeps every level with its first day, and each
day's prices count only against the stop that day had.

It sells when the first of these happens:

- the stop is hit
- 20 trading days are up, unless the reviewer extends it. Extending holds **10 more trading days**, then asks again, with no fixed limit.
  It takes a chance above 50% to beat SPY over those days, and that chance is scored
- an earnings report is due before the next close, unless holding through it was chosen
- the reviewer finds published news that broke the reason for buying, with the link to it. A lower price alone isn't one, and the reviewer
  isn't shown the profit or loss
- every slot is in use and a new pick is clearly better, going by the last session's picks that didn't fit: one swap a day at most, and the default is none.
  Both sides happen in one step in the last hour (`fp swap`): if the new stock is refused, the old one stays

## How it's measured

Every stock the finder named and the readers read is followed for 5 and 20 trading days, less SPY's move, whether it was bought or not
(`private/logs/followed.jsonl`). `fp summary` sets each agent's choices against the ones it didn't make.

**The question fixed in advance:** do the decider's buys beat the stocks it passed on? It passes when the 95% range of the
difference, drawn by whole weeks, is above zero and the buys beat SPY after costs of 0.25% a side. There's no verdict before **60
finished buys over 12 weeks**. Even then only a large edge would show: with swings this big, 60 buys can tell a 5% edge from
luck, not a 1% one.

**The count belongs to one set of rules.** Every answer is logged with the version of the rules (`RULES` in `fineprint/reads.py`) and
the commit it came from. When the agents' instructions or facts change, that version goes up and the count starts again, because
answers to a different question are a different test. `fp summary --all` counts everything.

**Everything else is a look around**, and with that many lines one or two will look good by luck:

- the weak picks on their own (`weak_picks`). They count as passes in the question above, because that's what the decider said
- the buys decided in the day's second round (`second_look`), when the first had left too few, and the buys the account really made
  (`bought`): code refuses some, and those still count in the question above
- the finder's picks against what it left out, against 10 random stocks from the same day's news (`against_chance`), the ones from the wider searches, and each news source
- the reader's scores, and the fixed checklist the bot used before the agents
- what the reviewer sold, extended and swapped did next. A pick is always scored at day 20, and an extension is scored on its own
- each finished trade against two simpler ways out: the first stop never moved, and no stop at all
- the decider and the second opinion where they agreed and where they didn't, and how many decisions each model made. The main
  question counts every decision, whoever made it; this line is the one that compares the two. They'll mostly agree, so a difference takes longer to show than the main question
- the account against SPY, and how well the decider's chances matched what happened

`fp quant` runs five checks on the closed paper trades: luck, how many ideas were tried, what a trade earns, the size, and whether
the result held up on new data. `fp paper costs` shows what the fills cost.

**Before changing a prompt or a model,** and after: `fp exam run`. It gives the reader about 30 saved documents whose right answers are known,
and the decider the same facts twice. It shows whether the facts still come out right and whether the decider agrees with itself.
It says nothing about returns, because the documents are old news and a model may know what happened next. `fp exam add` freezes a read as a
case; someone has to check its answers against the document before it counts.

**The graveyard** (`fp graveyard`) keeps every idea that was turned down or stopped, with the reason. A setup also stops by itself
once its paper losses go past a limit ([Guardrails](safety.md#guardrails)).

## What can go wrong

- **The edge may not be there,** or may be smaller than the costs. The record is the only way to know.
- **Everything falls together.** Twenty stocks bought on good news drop with the market. The weekly loss stop only stops new buys.
- **Gaps.** A stock can open far below its stop. Size is what limits that: a stock going to zero costs a twentieth of the account.
- **Paper fills are kind.** The ask and the bid at one moment, with no effect on the price. Small stocks would cost more in real life.
- **A confident agent can be wrong the same way twice.** The passes are followed for that reason.
- **Weak picks are the likeliest losers.** They're stocks the decider would rather not buy. They're bought to keep the account trading and to
  learn from, and the record says how they do.
- **Missed runs.** A timer on one machine starts the runs. A missed run costs a day's picks and moves the stops a day late.
- **Usage.** Up to 50 reads a day plus the reviewer, and the decider and the second opinion up to twice each. Fable has its own share of a plan's weekly
  limit (half of it on a Max plan). When that's used up, the second opinion decides until it resets, and selling is already done by
  then: it comes first in the run. The weekly review tracks it.
