"""The strategy: buy shares on good news and hold them HOLD sessions, because investors are slow to act on what the news says.
The paper account's only strategy. Nothing here can place a live order.

Agents (.claude/agents/) do the judging, each with its own job, and each one's answer is logged with its reason:

    finder    which stocks have news worth reading (`fp feed`, `find`)                -> logs/finds.jsonl
    reader    what the news says, as a fixed form with quotes (`fp read add`)         -> private/reads/
    decider   is it a good buy for the whole hold? It starts fresh, gets the read's facts without the reader's
              opinions plus what code measured (`facts`), and argues against the buy first (`decide`). A second
              agent answers the same question on the session's own model, unseen by the first. `settle` makes the
              decision: the decider's answer, or the second one when DECIDER_MODEL couldn't give it
                                                          -> logs/answers.jsonl, then logs/decisions.jsonl

The account has to trade, so too little to choose from sends the agents back to look further: `find` keeps room for a wider
search, `more_research` says when the day's picks are too few, and a read that was passed on can be read deeper and
judged again. Only after that research (logs/research.jsonl), when there's still nothing to buy, `best_left` makes the pass
with the highest chance the day's buy, marked `weak`, if that chance is WEAK_MIN_CHANCE or more: the decider's own answer stays a pass, and the scoring keeps the two
apart.

    reviewer  a different agent from the one that bought: has anything broken the reason for holding (`review`)?
              A lower price alone hasn't. After HOLD sessions it decides whether to hold EXTEND more, again and again
              if it's still a buy today. It may raise a stop, and with every slot in use swap the weakest holding for
              a new pick that's clearly better after costs; the default is no swap     -> logs/reviews.jsonl

Code keeps what protects the account. `buy` places the order only when:
    paper trading is on, and the decision to buy was made today or the session before (a weak pick: today)
    the stock isn't held already, isn't a leveraged fund, wasn't halted or facing delisting in its read
    the owner doesn't hold it, and neither they nor the bot sold it at a loss in the last 30 days (mine.py)
    fewer than SLOTS positions are open, and fewer than MAX_PER_SECTOR in its sector
    price MIN_PRICE or more, MIN_DOLLAR_VOLUME or more traded a day, a bid/ask spread of MAX_SPREAD_PCT or less
    the quote is one the hook recorded in the last paper.QUOTE_MIN minutes, and it agrees with a second source's price
        from the last FRESH_MIN minutes
    no pick with a higher chance can still be bought
    no report before the next close, unless the decider chose to hold through it
    and the paper account's own checks pass: blocked symbols, the daily count, the order limits, the entry window, the
    loss stops and the cash (paper.py, guardrails.py)

Each buy is 1/SLOTS of the account. It's sold HOLD sessions later unless the reviewer extends it, the session before an
earnings report (unless the decider chose to hold through it), when the reviewer says to, or at its safety stop: STOP_PCT
below the highest close since the buy, and TIGHT_STOP_PCT below it once that close is TIGHT_AFTER_PCT above the entry.
The stop rests as an order and only moves up. It's meant to be hit rarely: drift is slow, and a tight stop would sell on
noise. `exits` does the selling, `swap` sells one holding and buys another or does neither, and `day` raises the stops and logs the account after the close (logs/stops.jsonl).
"""

import collections
import contextlib
import functools
import json
import math
import random
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

from . import exits, guardrails, init, leveraged, mine, paper, paths, reads, record, sessions, washlog

# The settings, all in one place.
HOLD = 20                  # sessions, then the reviewer decides
EXTEND = 10                # sessions more each time it extends
SLOTS = 20                 # positions at once, each 1/SLOTS of the account
STOP_PCT = 25.0            # the stop, below the highest close since the buy
TIGHT_AFTER_PCT = 20.0     # once that close is this far above the entry,
TIGHT_STOP_PCT = 15.0      # the stop is this far below it
RAISED_STOP_PCT = 10.0     # the closest to the price that the reviewer may put a stop
CONTROL = 10               # random stocks from the day's feed, followed to see whether the finder's choice beats chance
MAX_FINDS = 50             # stocks read in a day, every search together
READS_WANTED = 10          # reads waiting for a decision; with fewer, the finder searches wider
PICKS_WANTED = 2           # stocks to buy in a day, one of them a spare in case code refuses the other
LAST_CALL_MIN = 10         # minutes before the close when a weak pick stops waiting for reads nobody judged
WEAK_MIN_CHANCE = 0.45     # a pass below this is never bought as a weak pick,
WEAK_NEVER = {"pending_offering", "going_concern", "promotion", "stale_news"}  # nor one with any of these red flags
LOOK_AGAIN = 6             # passes a reader looks at again, one reader's worth
SEEN_SESSIONS = 3          # how far back the wider search goes, and skips what was already read
MAX_PER_SECTOR = 5
MIN_PRICE = 5.0
MIN_DOLLAR_VOLUME = 5e6    # average traded a day, $
MAX_SPREAD_PCT = 1.0
FRESH_MIN = 10
MAX_QUOTE_GAP_PCT = 3.0    # between the quote and the second source
OFFERING_DAYS = 180
SOURCES = ("sec", "headlines", "wires", "scan", "earnings", "search")
DECIDER_MODEL = "claude-fable-5-2"  # what .claude/agents/decider.md asks for
AGENTS = ("decider", "second-opinion")
RENAMED = {"drift-decider": "decider", "drift-second": "second-opinion"}  # in answers logged before the rename
SAME_FACTS_MIN = 60        # both get the facts looked up once, so they judge the same numbers
ASPECTS = ("news_lasts", "not_priced_in", "earnings", "dilution", "trading_cost", "market_and_holdings")
LEANS = ("for", "neutral", "against")
UNTRADABLE = {"halt", "delisting"}
TAG = "[fine-print]"
LABELLED = ("finds", "control", "answers", "decisions", "reviews")  # their rows say which version of the bot wrote them


@dataclass
class Places:
    """The files the strategy reads and writes (tests point them at a temporary folder)."""
    logs: Path = paths.LOGS
    reads: Path = paths.READS
    plans: Path = exits.PLANS
    journal: Path = record.JOURNAL
    paper: Path = field(default_factory=lambda: paper.PAPER)


class Look:
    """Where the facts come from; tests swap it. Every lookup can fail, and the caller says so instead of guessing."""

    def daily(self, symbol: str, first: date) -> dict:
        from . import market
        return market.daily(symbol, first)

    def last(self, symbol: str) -> tuple[float, datetime] | None:
        from . import market
        return market.last(symbol)

    def fundamentals(self, symbol: str) -> dict:
        from . import market
        got = market.fundamentals(symbol)
        if "error" in got:
            raise ValueError(got["error"])
        return got

    def earnings(self, symbol: str) -> date | None:
        from . import market
        return market.next_earnings(symbol, strict=True)

    def news(self, symbol: str, hours: float) -> dict:
        from . import news
        news.load_env()
        return news.gather(symbol, hours)


def load(name: str, at: Places | None = None) -> list[dict]:
    """Every row of one of the strategy's logs ("finds", "research", "facts", "answers", "decisions", "reviews", "stops", "refused", "account"), oldest first."""
    f = (at or Places()).logs / f"{name}.jsonl"
    if not f.exists():
        return []
    rows = [json.loads(line) for line in f.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [{**r, "agent": RENAMED.get(r["agent"], r["agent"])} if "agent" in r else r for r in rows]


@functools.cache
def _version() -> dict:
    """{"rules": what the agents are asked (reads.RULES), "code": the commit}, the commit left out when git can't say."""
    try:
        code = init.git("rev-parse", "--short", "HEAD", check=False).stdout.strip()
    except OSError:
        code = ""
    return {"rules": reads.RULES, **({"code": code} if code else {})}


def _append(name: str, rows: list[dict], at: Places) -> None:
    paths.ensure(at.logs)
    if name in LABELLED:
        rows = [{**r, **_version()} for r in rows]
    with (at.logs / f"{name}.jsonl").open("a", encoding="utf-8") as f:
        f.writelines(json.dumps(r) + "\n" for r in rows)


def _text(row: dict, *names: str) -> None:
    for n in names:
        if not str(row.get(n) or "").strip():
            raise ValueError(f"{row.get('symbol', 'a row')}: say {n}")


# ---- the agents' answers

def find(form: dict, now: datetime, at: Places | None = None, wider: bool = False) -> dict:
    """Log what the finder chose to have read (`candidates`) and what it looked at and left out (`left_out`), each with
    the source that turned it up and why. Leaving out is logged so the choice itself can be tested. wider: it came from
    the wider search, logged so those picks can be scored on their own."""
    at, today = at or Places(), now.date().isoformat()
    seen = {r["symbol"]: r["picked"] for r in load("finds", at) if r["date"] == today}
    rows = []
    for picked, part in ((True, "candidates"), (False, "left_out")):
        for r in form.get(part) or []:
            sym = str(r.get("symbol", "")).upper()
            if not reads.TICKER_RE.fullmatch(sym):
                raise ValueError(f"bad symbol {r.get('symbol')!r}")
            if r.get("source") not in SOURCES:
                raise ValueError(f"{sym}: source is one of {', '.join(SOURCES)}")
            _text({**r, "symbol": sym}, "why")
            if picked and leveraged.is_fund(sym):
                raise ValueError(f"{sym} is a leveraged or inverse fund")
            if seen.get(sym) or (sym in seen and not picked):
                continue
            seen[sym] = picked
            rows.append({"date": today, "at": now.isoformat(timespec="seconds"), "symbol": sym, "picked": picked,
                         "source": r["source"], "why": r["why"].strip(), **({"wider": True} if wider else {})})
    if skip := mine.among([r["symbol"] for r in rows if r["picked"]], now.date(), at.logs):
        raise ValueError("the bot can't buy these now, so leave them out and bring others: "
                         + "; ".join(f"{s} ({why})" for s, why in skip.items()))
    if sum(seen.values()) > MAX_FINDS:
        raise ValueError(f"{sum(seen.values())} stocks to read today; the most is {MAX_FINDS}")
    _append("finds", rows, at)
    if wider:  # also when it found nothing: `best_left` needs to know that it was done
        _research("searched", now, at)
    return {"to_read": [r["symbol"] for r in rows if r["picked"]], "left_out": sum(not r["picked"] for r in rows)}


def _research(event: str, now: datetime, at: Places) -> None:
    _append("research", [{"date": now.date().isoformat(), "at": now.isoformat(timespec="seconds"), "event": event}], at)


def _researched(now: datetime, at: Places) -> bool:
    """Whether a wider search was saved today after `more_research` asked for one."""
    events = [r["event"] for r in load("research", at) if r["date"] == now.date().isoformat()]
    return "asked" in events and "searched" in events[events.index("asked"):]


def narrow(feed: dict, now: datetime, blocked: dict[str, str], prices, at: Places | None = None) -> dict:
    """The market's news (news.feed) less the stocks code would refuse anyway, so the finder doesn't spend reads on them:
    blocked, the owner's own, funds, and under MIN_PRICE by `prices` (a lookup for all of them at once; when it fails, they stay).
    What's dropped is counted. The day's first feed also draws the control group, which the finder isn't told about."""
    at, stocks = at or Places(), feed["stocks"]
    mine_ = mine.among(stocks, now.date(), at.logs)
    why = {s: "blocked" if s in blocked else "yours, or sold at a loss lately" if s in mine_ else "a leveraged fund"
           for s in stocks if s in blocked or s in mine_ or leveraged.is_fund(s)}
    dropped: dict[str, object] = {}
    try:
        why.update({s: f"under ${MIN_PRICE:g}" for s, px in prices([s for s in stocks if s not in why]).items() if px < MIN_PRICE})
    except Exception as e:
        dropped["price_check"] = f"failed, so cheap stocks are still in the list: {type(e).__name__}: {e}"[:200]
    kept = {s: rows for s, rows in stocks.items() if s not in why}
    today = now.date().isoformat()
    if kept and not any(r["date"] == today for r in load("control", at)):
        drawn = random.Random(today).sample(sorted(kept), min(CONTROL, len(kept)))
        _append("control", [{"date": today, "symbol": s} for s in drawn], at)
    return {"stocks": kept, "sources": feed["sources"], "dropped": {**collections.Counter(why.values()), **dropped}}


def seen(now: datetime, at: Places | None = None) -> dict:
    """What the wider search needs to know: the stocks chosen in the last SEEN_SESSIONS sessions (don't bring them again),
    the ones left out today (worth another look), and how many more can be read today."""
    at, today = at or Places(), now.date()
    first = today
    for _ in range(SEEN_SESSIONS):
        first = sessions.before(first)
    rows = {(f["date"], f["symbol"]): f for f in load("finds", at) if f["date"] >= first.isoformat()}
    chosen = {s for (_, s), f in rows.items() if f["picked"]}
    mine = [f for (d, _), f in rows.items() if d == today.isoformat()]
    return {"already_chosen": sorted(chosen), "left_out_today": [{k: f[k] for k in ("symbol", "source", "why")} for f in mine
                                                                 if not f["picked"] and f["symbol"] not in chosen],
            "can_still_be_read": MAX_FINDS - sum(f["picked"] for f in mine)}


def decidable(now: datetime, at: Places | None = None) -> list[str]:
    """The reads waiting for a decision: found news that isn't noise (materiality 2 or more), saved today or the session
    before (so a missed run is made up the next day), not decided yet at their latest revision, and not already held
    (that news is the reviewer's)."""
    at = at or Places()
    done, held = {(d["read"], d["revision"]) for d in load("decisions", at)}, {h["symbol"] for h in holdings(at)}
    first = sessions.before(now.date()).isoformat()
    return [r["id"] for r in reads.all_reads(at.reads, since=first)
            if r["catalyst_type"] != "none_found" and r["materiality"] >= 2
            and r["id"][:10] <= now.date().isoformat() and (r["id"], r["revision"]) not in done and r["ticker"] not in held]


def facts(rid: str, now: datetime, at: Places | None = None, look: Look | None = None) -> dict:
    """What the decider gets for one read: the news as facts (the reader's opinions left out), and what code can measure
    about the next HOLD sessions. A lookup that fails is named in `missing`, never guessed."""
    at, look = at or Places(), look or Look()
    read = reads.load(rid, at.reads)
    sym, today = read["ticker"], now.date()
    day = min(date.fromisoformat(d) for d in (rid[:10], read.get("first_session") or rid[:10]))  # when the news could first move it
    out: dict = {"read": rid, "revision": read["revision"], "symbol": sym, "at": now.isoformat(timespec="seconds"),
                 "news": {**{k: read.get(k) for k in reads.REQUIRED if k not in reads.OPINIONS and k != "ticker"},
                     "quotes_not_confirmed": read.get("unconfirmed", []), "first_session": day.isoformat()}}
    missing = []

    def part(name, fn):
        try:
            out[name] = fn()
        except Exception as e:
            missing.append(f"{name}: {type(e).__name__}: {e}"[:200])

    def price():
        bars = look.daily(sym, day - timedelta(days=100))
        before = [d for d in sorted(bars) if d < day.isoformat()][-21:]
        last = bars[max(bars)]["close"]
        base = bars[before[-1]]["close"]
        moves = [abs(bars[b]["close"] / bars[a]["close"] - 1) for a, b in zip(before, before[1:])]
        return {"now": round(last, 2), "since_the_news_pct": _pct(last, base),
                "20_sessions_before_the_news_pct": _pct(base, bars[before[0]]["close"]),
                "usual_daily_move_pct": round(sum(moves) / len(moves) * 100, 2),
                "dollar_volume_a_day": round(sum(bars[d]["close"] * bars[d]["volume"] for d in before) / len(before))}

    def company():
        f = look.fundamentals(sym)
        return {k: f.get(k) for k in ("sector", "industry", "marketCap", "totalCash", "totalDebt", "freeCashflow",
                                      "revenueGrowth", "priceToSalesTrailing12Months", "shortPercentOfFloat")}

    def offerings():
        got = look.news(sym, OFFERING_DAYS * 24)
        if "filings" not in got:
            raise ValueError(got.get("filings_error", "no filings"))
        return [f"{f['form']} {f['accepted'][:10]}" for f in got["filings"] if f["form"].startswith(("S-", "424B"))]

    def report():
        er = look.earnings(sym)
        return {"next": er.isoformat() if er else None,
                "inside_the_hold": er <= sessions.after(today, HOLD) if er else None}

    def market():
        spy = look.daily("SPY", today - timedelta(days=100))
        closes = [spy[d]["close"] for d in sorted(spy)]
        vix = look.daily("VIX", today - timedelta(days=10))
        return {"spy_20_sessions_pct": _pct(closes[-1], closes[-21]),
                "spy_against_its_50_day_average_pct": _pct(closes[-1], sum(closes[-50:]) / len(closes[-50:])),
                "vix": round(vix[max(vix)]["close"], 1)}

    def account():
        held = holdings(at)
        return {"open": held, "free_slots": SLOTS - len(held)}

    for name, fn in (("price", price), ("company", company), ("share_sales_registered_lately", offerings),
                     ("earnings_report", report), ("market", market), ("account", account)):
        part(name, fn)
    if missing:
        out["missing"] = missing
    _append("facts", [out], at)
    return out


def same_facts(rid: str, now: datetime, at: Places | None = None, look: Look | None = None) -> dict:
    """The facts looked up for this read in the last SAME_FACTS_MIN minutes, if nothing was missing, else a new look."""
    at = at or Places()
    rev = reads.load(rid, at.reads)["revision"]
    return next((f for f in reversed(load("facts", at)) if f["read"] == rid and f["revision"] == rev and not f.get("missing")
                 and now - datetime.fromisoformat(f["at"]) < timedelta(minutes=SAME_FACTS_MIN)), None) or facts(rid, now, at, look)


def review_facts(now: datetime, at: Places | None = None, look: Look | None = None) -> dict:
    """What the reviewer gets: each holding's reason for buying, the facts from that day, its news since the last session,
    its stop and its next report; the facts as they are today for one whose hold is up (`decide_now`); and, when every
    slot is in use, the latest picks that found no room."""
    at, look = at or Places(), look or Look()
    held, bought = holdings(at), _bought(at)
    then = {f["read"]: f for f in reversed(load("facts", at))}  # the first look at each
    hours = (now.date() - sessions.before(now.date())).days * 24 + 2
    out, plans = [], {p["symbol"]: p for p in _plans(at)}
    for h in held:
        d = bought.get(h["symbol"], {})
        got, plan = look.news(h["symbol"], hours), plans.get(h["symbol"], {})
        er = _report(plan, look, at) if plan else None
        due = h["sessions_left"] is not None and h["sessions_left"] <= 0
        out.append({**h, "bought_because": d and _reason(d),
                    "case_against_then": d.get("case_against"), "facts_then": {
                        k: v for k, v in then.get(d.get("read"), {}).items() if k in ("news", "price", "earnings_report")},
                    "next_report": er.isoformat() if er else None, "earnings_plan": plan.get("earnings"),
                    "news_since": [", ".join([f['form'], f['accepted'][:16], f['url'], *f.get("press_release", [])]) for f in got.get("filings", [])]
                    + [f"{n['headline']}, {n['time']}, {n['url']}" for n in got.get("news", [])][:8],
                    **{k: v for k, v in got.items() if k.endswith("_error")},
                    **({"decide_now": facts(d["read"], now, at, look)} if due and d else {})})
    return {"holdings": out, "no_room_for": _no_room(now, at) if len(held) >= SLOTS else []}


def _no_room(now: datetime, at: Places) -> list[dict]:
    """The picks from today and the session before that weren't bought, less the ones code would refuse whatever the
    price. The review comes before the day's decisions, so they're mostly the session before's."""
    held = {h["symbol"] for h in holdings(at)}
    return [{k: d[k] for k in ("symbol", "p_beats_spy", "why", "case_against", "sector")} for d in _latest(at).values()
            if _open(d, now.date()) and d["symbol"] not in held and not _never(d, holdings(at), at)]


def review(form: dict, now: datetime, at: Places | None = None) -> dict:
    """Save the day's review, once: {"holdings": [{"symbol", "verdict", "why", "source", "raise_stop"}], "swap": null or
    {"out", "in", "why"}}. The verdict is keep or sell, and a sale needs a source: the link to what was published that broke
    the reason. When the hold is up it's extend (would we buy it today? then EXTEND more sessions, selling before a report
    unless `earnings_plan` says hold_through) or sell, with `p_beats_spy`, the chance it beats SPY over those EXTEND: above
    0.5 to extend. `raise_stop` is a price: above the stop, and RAISED_STOP_PCT or more below the last price."""
    at, today = at or Places(), now.date().isoformat()
    if any(r["date"] == today for r in load("reviews", at)):
        raise ValueError("today's review is already saved")
    held = {h["symbol"]: h for h in holdings(at)}
    rows, seen = [], set()
    for r in form.get("holdings") or []:
        h = held.get(r.get("symbol"))
        if not h or r["symbol"] in seen:
            raise ValueError(f"not held, or listed twice: {r.get('symbol')!r}")
        due = h["sessions_left"] is not None and h["sessions_left"] <= 0
        choices = ("extend", "sell") if due else ("keep", "sell")
        if r.get("verdict") not in choices:
            raise ValueError(f"{r['symbol']}: the verdict is {' or '.join(choices)}")
        _text(r, "why")
        if r["verdict"] == "sell" and not due and not str(r.get("source") or "").startswith(("https://", "http://")):
            raise ValueError(f"{r['symbol']}: selling early needs a source, the link to the news that broke the reason")
        p = r.get("p_beats_spy")
        if due and (isinstance(p, bool) or not isinstance(p, (int, float)) or not 0 <= p <= 1 or (p > 0.5) != (r["verdict"] == "extend")):
            raise ValueError(f"{r['symbol']}: p_beats_spy is the chance (0-1) it beats SPY over {EXTEND} more sessions: above 0.5 to "
                             "extend, 0.5 or less to sell")
        highest = round(h["price"] * (1 - RAISED_STOP_PCT / 100), 2)
        if (up := r.get("raise_stop")) is not None and not (h["stop"] or math.inf) < up <= highest:
            raise ValueError(f"{r['symbol']}: a raised stop goes above {h['stop']} and no higher than {highest}, {RAISED_STOP_PCT:g}% below "
                             "the price")
        if r.get("earnings_plan", "sell_before") not in ("sell_before", "hold_through"):
            raise ValueError(f"{r['symbol']}: earnings_plan is sell_before or hold_through")
        if (px := r.get("price")) is not None and (r["verdict"] != "sell" or isinstance(px, bool) or not isinstance(px, (int, float)) or px <= 0):
            raise ValueError(f"{r['symbol']}: price is for selling a stock that stopped trading: what its source says it's worth")
        seen.add(r["symbol"])
        rows.append({k: r[k] for k in ("symbol", "verdict", "why", "source", "raise_stop", "earnings_plan", "p_beats_spy", "price")
                     if r.get(k) is not None})
    if left := sorted(set(held) - seen):
        raise ValueError(f"no verdict on {', '.join(left)}")
    if s := form.get("swap"):
        if len(held) < SLOTS or s.get("in") not in {p["symbol"] for p in _no_room(now, at)} or s.get("out") not in held:
            raise ValueError("a swap needs every slot in use, a holding to sell, and one of the latest picks with no room")
        _text({"symbol": s["out"], **s}, "why")
        rows = [r for r in rows if r["symbol"] != s["out"]]
        rows.append({"symbol": s["out"], "verdict": "swap", "for": s["in"], "why": s["why"]})
    rows = [{"date": today, "at": now.isoformat(timespec="seconds"), "sessions_left": held[r["symbol"]]["sessions_left"],
             **r} for r in rows]
    _append("reviews", rows, at)
    for r in rows:
        if r["verdict"] == "extend":
            exits.update(r["symbol"], at.plans, hold=held[r["symbol"]]["sessions"] + EXTEND,
                         earnings=r.get("earnings_plan", "sell_before"))
        if r.get("raise_stop") and r["verdict"] in ("keep", "extend"):
            _raise(r["symbol"], r["raise_stop"], "reviewer: " + r["why"], now, at)
    return {"sell": [r["symbol"] for r in rows if r["verdict"] == "sell"], "swap": s or None,
            "kept": sum(r["verdict"] in ("keep", "extend") for r in rows)}


def _raise(sym: str, stop: float, why: str, now: datetime, at: Places) -> None:
    """Move a stop up, in the plan and in the resting order. It counts from the next session: a daily bar can't say
    whether today's low came before or after the change."""
    old = next(p["stop"] for p in _plans(at) if p["symbol"] == sym)
    exits.raise_stop(sym, stop, at.plans, since=sessions.after(now.date(), 1).isoformat())
    paper.move_stop(sym, stop, at.paper)
    _append("stops", [{"date": now.date().isoformat(), "symbol": sym, "from": old, "to": stop, "why": why}], at)


def decide_all(forms: list[dict], now: datetime, at: Places | None = None, agent: str = AGENTS[0]) -> list[dict]:
    """Save one agent's answers, all of them or none, so an agent that got one wrong can fix it and send the same list
    again. The error names everything that's wrong. An answer on one read, given once: {"read", "case_against",
    "aspects": {name: {"lean", "why"}}, "p_beats_spy", "earnings_plan", "verdict", "why", "open_question"}. The question is
    optional: the one fact that could change a pass. It needs the facts to have been looked up for that read first.
    One given after `more_research` asked for more is marked `second_look`. Nothing can be bought on them until `settle`."""
    at, rows, wrong = at or Places(), [], []
    asked = any(r["event"] == "asked" and r["date"] == now.date().isoformat() for r in load("research", at))
    for form in forms:
        try:
            if not isinstance(form, dict):
                raise ValueError(f"an answer is a JSON object, not {form!r:.60}")
            row = _answer(form, now, at, agent)
            if any(r["read"] == row["read"] for r in rows):
                raise ValueError(f"{row['symbol']}: it's in the list twice")
            rows.append({"agent": agent, **row, **({"second_look": True} if asked else {})})
        except ValueError as e:
            wrong.append(str(e))
    if wrong:
        raise ValueError(("nothing was saved. Fix this and send the whole list again: " if len(forms) > 1 else "") + "; ".join(wrong))
    _append("answers", rows, at)
    return rows


def decide(form: dict, now: datetime, at: Places | None = None, agent: str = AGENTS[0]) -> dict:
    """`decide_all` for a single answer."""
    return decide_all([form], now, at, agent)[0]


def _answer(form: dict, now: datetime, at: Places, agent: str) -> dict:
    """One answer as it's logged; raises ValueError for what's wrong with it."""
    rid = form.get("read") or ""
    read = reads.load(rid, at.reads)
    sym = read["ticker"]
    if rid not in decidable(now, at):
        raise ValueError(f"{rid} isn't waiting for a decision (`fp facts` lists the ones that are)")
    if agent in _answers(rid, read["revision"], now, at):
        raise ValueError(f"{sym}: already answered")
    known = [f for f in load("facts", at) if f["read"] == rid and f["revision"] == read["revision"]]
    if not known:
        raise ValueError(f"look at the facts first: fp facts {rid}")
    if form.get("verdict") not in ("buy", "pass"):
        raise ValueError(f"{sym}: verdict is buy or pass")
    p = form.get("p_beats_spy")
    if isinstance(p, bool) or not isinstance(p, (int, float)) or not 0 <= p <= 1:
        raise ValueError(f"{sym}: p_beats_spy is a chance from 0 to 1")
    if (form["verdict"] == "buy") != (p > 0.5):
        raise ValueError(f"{sym}: {form['verdict']} at {p:g} doesn't fit. p_beats_spy is the chance after costs, so a buy is above "
                         "0.5 and a pass is 0.5 or less; correct the one you don't mean")
    if form.get("earnings_plan") not in ("sell_before", "hold_through"):
        raise ValueError(f"{sym}: earnings_plan is sell_before or hold_through")
    aspects = form.get("aspects") or {}
    for a in ASPECTS:
        x = aspects.get(a) or {}
        if x.get("lean") not in LEANS or not str(x.get("why") or "").strip():
            raise ValueError(f"{sym}: aspects.{a} needs a lean ({', '.join(LEANS)}) and a why")
    row = {"date": now.date().isoformat(), "at": now.isoformat(timespec="seconds"), "symbol": sym, "read": rid,
           "revision": read["revision"], "verdict": form["verdict"], "p_beats_spy": p,
           "case_against": form.get("case_against"), "aspects": {a: aspects[a] for a in ASPECTS},
           "earnings_plan": form["earnings_plan"], "why": form.get("why"), "open_question": form.get("open_question"),
           "sector": (known[-1].get("company") or {}).get("sector")}
    _text(row, "case_against", "why")
    return row


def ran_on(agent: str, models: list[str], now: datetime, at: Places | None = None) -> None:
    """Log the models an agent really ran on, once it has finished (the SubagentStop hook, hook.py). Claude Code can
    switch one that's flagged, out of its limit or down to another model without failing it."""
    _append("answers", [{"agent": agent, "at": now.isoformat(timespec="seconds"), "models": models}], at or Places())


def _answers(rid: str, revision: int, now: datetime, at: Places) -> dict[str, dict]:
    """{agent: today's answer on this read}, each with the models it ran on ([] when that isn't known)."""
    out, rows = {}, load("answers", at)
    for i, r in enumerate(rows):
        if r.get("read") == rid and r["revision"] == revision and r["date"] == now.date().isoformat():
            out[r["agent"]] = {**r, "models": next((x["models"] for x in rows[i:] if "models" in x and x["agent"] == r["agent"]), [])}
    return out


def settle(now: datetime, at: Places | None = None) -> list[dict]:
    """Turn today's answers into decisions, and list what can be bought today with today's passes, the best first: safe to
    run again, and it still shows the last session's picks that aren't held. The decider's counts, unless it gave none or any of it
    came from another model than DECIDER_MODEL: then the second one does, and `instead` says why. The answer that wasn't
    used is kept beside it (`other`) and never affects a trade."""
    at, rows = at or Places(), []
    for rid in decidable(now, at):
        got = _answers(rid, reads.load(rid, at.reads)["revision"], now, at)
        first, second = (got.get(a) for a in AGENTS)
        strays = [m for m in (first or {}).get("models", []) if not m.startswith(DECIDER_MODEL)]
        why = "the decider gave no answer" if not first else f"the decider ran on {', '.join(strays)}" if strays else None
        used, other = (second, first) if why and second else (first, second)
        if not used:
            continue
        rows.append({**used, "date": now.date().isoformat(), "at": now.isoformat(timespec="seconds"),
                     **({"instead": why} if why else {}),
                     "other": other and {k: other[k] for k in ("agent", "models", "verdict", "p_beats_spy", "why")}})
    _append("decisions", rows, at)
    today, held = now.date(), holdings(at)
    names = {h["symbol"] for h in held}
    rows = [d for d in _latest(at).values() if d["date"] == today.isoformat() or _open(d, today) and d["symbol"] not in names]
    rows = [{**d, "cant_buy": no} if d["verdict"] == "buy" and d["symbol"] not in names and (no := _never(d, held, at)) else d
            for d in rows]
    return sorted(rows, key=lambda d: (d["verdict"] != "buy", -d["p_beats_spy"]))


def _latest(at: Places) -> dict[str, dict]:
    """{symbol: the last decision on it}. A read that was looked at again has more than one."""
    return {d["symbol"]: d for d in load("decisions", at)}


def _reason(d: dict) -> str:
    return ("weak pick, the decider passed: " if d.get("weak") else "") + d["why"]


def _open(d: dict, today: date) -> bool:
    """Whether a decision still says to buy: made today or the session before; a weak pick counts only on its day."""
    return d["verdict"] == "buy" and d["date"] >= (today if d.get("weak") else sessions.before(today)).isoformat()


def _refused_today(now: datetime, at: Places) -> list[dict]:
    """Today's refusals from the time buying was open."""
    return [r for r in load("refused", at) if r["at"][:10] == now.date().isoformat()
            and guardrails.window({"side": "buy"}, datetime.fromisoformat(r["at"]))[0]]


def _day(now: datetime, at: Places) -> tuple[int, int, list[str], list[dict]]:
    """Today so far: slots free, stocks bought, the picks that can still be bought, and the passes that could be instead,
    each less the ones code would refuse or has refused."""
    held, latest = holdings(at), _latest(at)
    out = {h["symbol"] for h in held} | {r["symbol"] for r in _refused_today(now, at)}
    can = [d for d in latest.values() if d["symbol"] not in out and not _never(d, held, at)]
    return (SLOTS - len(held), len(paper._ledger_today(paper.load(at.paper), now.date().isoformat())),
            [d["symbol"] for d in can if _open(d, now.date())],
            [d for d in can if d["verdict"] == "pass" and d["date"] == now.date().isoformat()])


def more_research(now: datetime, at: Places | None = None) -> dict | None:
    """What to look into when today's picks are fewer than PICKS_WANTED (or the free slots), else None: the passes a reader
    should read deeper, the closest first, with the fact the decider was missing. It says nothing about what the
    decider thought of them. None too once the search it asked for was done: one extra round a day.
    A pick whose facts already had it under MIN_PRICE doesn't count, since `buy` will most likely refuse it. It stays a
    pick, so it's still bought if its price is back at MIN_PRICE or more by then."""
    at = at or Places()
    free, bought, ready, passes = _day(now, at)
    latest = _latest(at)
    ready = [s for s in ready if _measured(latest[s], at).get("now", 0) >= MIN_PRICE]
    if bought + len(ready) >= min(PICKS_WANTED, bought + free) or _researched(now, at):
        return None
    _research("asked", now, at)
    return {"can_be_bought": ready, "wanted": PICKS_WANTED,
            "read_deeper": [{"symbol": d["symbol"], "read": d["read"], "question": d.get("open_question")} for d in
                            sorted(passes, key=_chance, reverse=True)[:LOOK_AGAIN]]}


def ready(now: datetime, at: Places | None = None) -> list[str]:
    """The picks that can still be bought today, best first."""
    at = at or Places()
    latest = _latest(at)
    return sorted(_day(now, at)[2], key=lambda s: _chance(latest[s]), reverse=True)


def _chance(d: dict) -> tuple[float, int]:
    leans = [x["lean"] for x in d["aspects"].values()]
    return d["p_beats_spy"], leans.count("for") - leans.count("against")


def best_left(now: datetime, at: Places | None = None) -> dict:
    """The day's buy when buying is open, nothing was bought, no pick is left and the extra research was done (if it wasn't,
    this asks for it) and judged: the pass with the highest chance, logged as a buy with `weak`. Every check in `buy`
    still applies to it, and it needs WEAK_MIN_CHANCE and none of WEAK_NEVER. After a refusal the next call gives the next one. What wasn't judged LAST_CALL_MIN before the
    close no longer holds it up.
    Nothing when every slot is in use, no pass is left, or an account limit stopped the last buy."""
    at = at or Places()
    ok, why = guardrails.window({"side": "buy"}, now)
    if not ok:
        raise ValueError(why)
    free, bought, ready, passes = _day(now, at)
    why = ("bought today already" if bought else f"buy these first: {', '.join(ready)}" if ready else
           "every slot is in use" if free <= 0 else
           "an account limit refused a buy today" if any(r.get("account") for r in _refused_today(now, at)) else
           None)
    if not why and not _researched(now, at):
        return {"weak_pick": None, "why": "the extra research comes first", "more_research": more_research(now, at)}
    if not why and (waiting := decidable(now, at)) and sessions.minutes_to_close(now) > LAST_CALL_MIN:
        why = f"judge these first: {', '.join(waiting)}"
    close = [d for d in passes if d["p_beats_spy"] >= WEAK_MIN_CHANCE
             and not WEAK_NEVER & set(reads.load(d["read"], at.reads)["red_flags"])]
    if why := why or (None if close else f"none of the {len(passes)} passes left has a chance of {WEAK_MIN_CHANCE:.0%} or more and no "
                      "serious red flag" if passes else "nothing that was judged today is left to buy"):
        return {"weak_pick": None, "why": why}
    d = max(close, key=_chance)
    _append("decisions", [{**d, "at": now.isoformat(timespec="seconds"), "verdict": "buy", "weak": True}], at)
    return {"weak_pick": d["symbol"], "why": f"the highest chance of {len(passes)} passes, {d['p_beats_spy']:g}"}


# ---- orders (paper only)

NO_QUOTE = f"no quote from the last {paper.QUOTE_MIN} minutes: call get_equity_quotes for it, then try again"


def _pct(a: float, b: float) -> float:
    return round((a / b - 1) * 100, 2)


def _paper_on(at: Places) -> None:
    if not paper.active(at.paper):
        raise ValueError("paper trading isn't on, and the bot never places live orders")


def _plans(at: Places) -> list[dict]:
    return [p for p in exits.open_plans(exits.load(at.plans)) if p.get("hold")]


def _bought(at: Places) -> dict[str, dict]:
    """{symbol: the decision that bought it} for what's held."""
    by = {d["read"]: d for d in load("decisions", at) if d["verdict"] == "buy"}
    return {p["symbol"]: by[p["read"]] for p in _plans(at) if p.get("read") in by}


def _report(plan: dict, look: Look, at: Places) -> date | None:
    """A holding's next report. When the lookup fails, the last date it gave: a report must not be missed because Yahoo
    was down."""
    known = plan.get("report") and date.fromisoformat(plan["report"])
    try:
        got = look.earnings(plan["symbol"])
    except Exception:
        return known
    if got and got != known:
        exits.update(plan["symbol"], at.plans, report=got.isoformat())
    return got


def holdings(at: Places | None = None) -> list[dict]:
    """The open positions as the agents see them: sector, sessions held and left, the last price seen and the stop. Not the
    P/L, which is no reason to buy, keep or sell anything."""
    at = at or Places()
    if not at.paper.exists():
        return []
    sectors = {k: d["sector"] for k, d in _bought(at).items()}
    plans, today, out = {p["symbol"]: p for p in _plans(at)}, guardrails.now_et().date(), []
    for k, p in paper.load(at.paper)["positions"].items():
        plan = plans.get(k)
        n = sessions.between(date.fromisoformat(plan["opened"][:10]), today) if plan else None
        out.append({"symbol": k, "sector": sectors.get(k), "sessions": n, "sessions_left": plan["hold"] - n if plan else None,
                    "price": p["mark"], "stop": plan and plan["stop"]})
    return out


def _check_quote(symbol: str, quote: tuple[float, float], now: datetime, look: Look) -> str | None:
    """Why the quote can't be trusted: the second source disagrees. "" when that source has nothing fresh."""
    got = look.last(symbol)
    if not got or now - got[1] > timedelta(minutes=FRESH_MIN):
        return ""
    gap = abs(_pct(sum(quote) / 2, got[0]))
    return f"the quote is {gap:g}% away from the last trade ({got[0]}); get a new one" if gap > MAX_QUOTE_GAP_PCT else None


def _measured(d: dict, at: Places) -> dict:
    """The price and volume in the latest facts for this decision's read, {} when they couldn't be looked up."""
    return next((f.get("price", {}) for f in reversed(load("facts", at)) if f["read"] == d["read"]), {})


def _never(d: dict, held: list[dict], at: Places) -> list[str]:
    """Why this pick can't be bought today, whatever the quote."""
    out = []
    if sum(h["sector"] == d["sector"] for h in held) >= MAX_PER_SECTOR:
        out.append(f"{MAX_PER_SECTOR} positions in {d['sector'] or 'an unknown sector'} already")
    if flags := UNTRADABLE & set(reads.load(d["read"], at.reads)["red_flags"]):
        out.append(", ".join(sorted(flags)))
    if leveraged.is_fund(d["symbol"]):
        out.append("a leveraged or inverse fund")
    if skip := mine.why(d["symbol"], guardrails.now_et().date(), at.logs):
        out.append(skip)
    volume = _measured(d, at).get("dollar_volume_a_day")
    if volume is None or volume < MIN_DOLLAR_VOLUME:
        out.append("unknown trading volume" if volume is None else
                   f"${volume:,.0f} traded a day is under ${MIN_DOLLAR_VOLUME:,.0f}")
    if _sold_since(d, at):
        out.append("sold since it was picked")
    return out


def _sold_since(d: dict, at: Places) -> bool:
    return any(c["key"] == d["symbol"] and c["closed"][:10] >= d["date"] for c in paper.load(at.paper).get("closed", []))


def log_dropped(now: datetime, at: Places | None = None) -> list[dict]:
    """Log the picks that never got as far as `buy` today, because `_never` left them out, with the reason: once a day each,
    as `dropped` rows beside the refusals. It decides nothing; without it a pick is a buy in the decisions and then just gone.
    One that was bought and sold again wasn't dropped."""
    at, today = at or Places(), now.date()
    held = holdings(at)
    out = {h["symbol"] for h in held} | {r["symbol"] for r in load("refused", at) if r["at"][:10] == today.isoformat()}
    rows = [{"at": now.isoformat(timespec="seconds"), "symbol": d["symbol"], "read": d["read"], "why": why, "dropped": True}
            for d in _latest(at).values() if _open(d, today) and d["symbol"] not in out and not _sold_since(d, at)
            and (why := _never(d, held, at))]
    _append("refused", rows, at)
    return rows


def _refusals(sym: str, d: dict | None, quote: tuple[float, float] | None, now: datetime, at: Places, look: Look) -> list[str]:
    today = now.date()
    if not d or not _open(d, today):
        return ["no decision to buy it from today or the session before"]
    if not quote:
        return [NO_QUOTE]
    bid, ask = quote
    held = holdings(at)
    out = _never(d, held, at)
    if any(h["symbol"] == sym for h in held) or any(p["symbol"] == sym for p in _plans(at)):
        out.append("already held")
    if len(held) >= SLOTS:
        out.append(f"all {SLOTS} positions are in use")
    if ask < MIN_PRICE:
        out.append(f"${ask:g} is under ${MIN_PRICE:g}")
    if not bid > 0 or (ask - bid) / ask * 100 > MAX_SPREAD_PCT:
        out.append(f"the bid and ask ({bid:g}, ${ask:g}) are more than {MAX_SPREAD_PCT:g}% apart")
    why = _check_quote(sym, quote, now, look)
    if why is not None:
        out.append(why or f"no price from the last {FRESH_MIN} minutes to check the quote against")
    if d["earnings_plan"] == "sell_before":
        try:
            er = look.earnings(sym)
            if er and today <= er <= sessions.after(today, 1) and not _already_out(d["read"], er, at):
                out.append(f"it reports on {er}, before the next close")
        except Exception as e:
            out.append(f"its next report couldn't be looked up ({type(e).__name__})")
    return out


def _already_out(rid: str, er: date, at: Places) -> bool:
    """Whether the read is about that very report: Yahoo keeps this morning's as "next" until it has the numbers."""
    return er.isoformat() <= rid[:10] and reads.load(rid, at.reads)["catalyst_type"] in ("earnings", "guidance")


def buy(symbol: str, quote: tuple[float, float] | None, now: datetime, at: Places | None = None, look: Look | None = None,
        cfg: dict | None = None, swapped: bool = False) -> dict:
    """Buy one of the decider's picks at the ask, with its exit plan and its resting safety stop. A pick with a higher
    chance goes first, unless code refused it today; asking out of order isn't logged as a refusal. swapped: the reviewer
    chose this one for a swap, so the order doesn't matter."""
    at, look, sym = at or Places(), look or Look(), symbol.upper()
    _paper_on(at)
    last = [d for d in load("decisions", at) if d["symbol"] == sym]
    d = last[-1] if last and last[-1]["verdict"] == "buy" else None
    thesis = d and f"{TAG} {_reason(d)}"
    ok, why = guardrails.window({"side": "buy"}, now)
    if ok and d and not swapped:
        ready, latest = _day(now, at)[2], _latest(at)
        if better := [s for s in ready if latest[s]["p_beats_spy"] > d["p_beats_spy"]]:
            raise ValueError(f"buy {max(better, key=lambda s: latest[s]['p_beats_spy'])} first: its chance is higher than {sym}'s")
    refused, account = [] if ok else [why], False
    refused = refused or _refusals(sym, d, quote, now, at, look)
    if not refused:
        ask = quote[1]
        state = paper.load(at.paper)
        qty = math.floor(min(paper.value(state) / SLOTS, state["cash"]) / ask * 1e4) / 1e4
        stop = round(ask * (1 - STOP_PCT / 100), 2)
        if qty <= 0:
            refused, account = ["no cash left"], True
        else:
            exits.add_hold(sym, ask, stop, HOLD, d["earnings_plan"], thesis, at.plans,
                          read=d["read"], report=_known(look, sym))
            res = paper.order(sym, "buy", qty, "limit", ask, quotes={sym: quote}, path=at.paper, cfg=cfg,
                              today=now.date(), has_plan=lambda s: exits.has_entry_plan(s, at.plans))
            if "fill" not in res:
                refused, account = [res.get("refused", "the order didn't fill")], True
                exits.close(sym, "never bought: " + refused[0], at.plans)
    if refused:
        _append("refused", [{"at": now.isoformat(timespec="seconds"), "symbol": sym, "read": d and d["read"],
                             "why": refused, **({"account": True} if account else {})}], at)
        return {"refused": refused}
    _rest_stop(sym, stop, at, cfg)
    _journal({"symbol": sym, "action": "trade", "type": "shares", "confidence": d["p_beats_spy"],
              "thesis": thesis, "source": f"read:{d['read']}", **({"weak": True} if d.get("weak") else {})}, at)
    return {"bought": sym, "shares": qty, "price": res["fill"]["price"], "cost": round(qty * ask, 2), "stop": stop,
            "sells_on": sessions.after(now.date(), HOLD).isoformat(), **({"weak": True} if d.get("weak") else {})}


def _known(look: Look, sym: str) -> date | None:
    try:
        return look.earnings(sym)
    except Exception:
        return None


def _rest_stop(sym: str, stop: float, at: Places, cfg: dict | None = None) -> dict:
    qty = paper.load(at.paper)["positions"][sym]["qty"]
    return paper.order(sym, "sell", qty, "stop_market", stop=stop, path=at.paper, cfg=cfg)


def _journal(entry: dict, at: Places) -> None:
    paths.ensure(at.journal.parent)
    with at.journal.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"time": datetime.now().isoformat(timespec="seconds"), **entry, "paper": True}) + "\n")


def _sold(sym: str, fill: dict, why: str, at: Places, on: date | None = None) -> dict:
    """Log a finished sale. A loss starts its 30 days, and says so when the owner bought the stock in the 30 before."""
    done, on = fill["position_closed"], on or guardrails.now_et().date()
    if done["pnl"] < 0:
        theirs = mine.bought_since(sym, on - timedelta(days=washlog.WINDOW_DAYS), at.logs)
        washlog.add(sym, -done["pnl"], on.isoformat(), f"washed already: you bought it on {theirs}" if theirs else "",
                    at.logs / washlog.LOG.name)
    _journal({"symbol": sym, "action": "exit", "confidence": 1, "thesis": why, "source": "", **done}, at)
    exits.close(sym, why, at.plans)
    return {"sold": sym, "price": fill["price"], "why": why, **done}


def sell(symbol: str, quote: tuple[float, float] | None, now: datetime, at: Places | None = None, look: Look | None = None,
         cfg: dict | None = None, why: str | None = None, price: float | None = None) -> dict:
    """Sell a whole position at the bid and close its plan. why: run_exits and swap pass their reason; without one, today's
    review has to have said to sell it. price: what a stock that stopped trading is worth, in place of a quote."""
    at, look, sym = at or Places(), look or Look(), symbol.upper()
    _paper_on(at)
    pos = paper.load(at.paper)["positions"].get(sym)
    if not pos:
        raise ValueError(f"{sym} isn't held")
    if not why:
        r = next((r for r in load("reviews", at) if r["symbol"] == sym and r["date"] == now.date().isoformat()
                  and r["verdict"] in ("sell", "swap")), None)
        if not r:
            return {"refused": ["today's review didn't say to sell it"]}
        if r["verdict"] == "swap":
            return {"refused": [f"it's to be swapped for {r['for']}: `fp swap` does both once buying opens"]}
        why = ("not extended: " if r["sessions_left"] is not None and r["sessions_left"] <= 0 else "reason broken: ") + r["why"]
    if price is not None:
        opened = next((p["opened"][:10] for p in _plans(at) if p["symbol"] == sym), now.date().isoformat())
        if price <= 0 or not _silent(look.daily(sym, now.date() - timedelta(days=14)), opened, now.date()):
            return {"refused": ["a price is only for a stock that stopped trading; this one needs a live quote"]}
        quote = (price, price)
    if not quote:
        return {"refused": [NO_QUOTE]}
    ok, reason = guardrails.window({"side": "sell"}, now)
    if not ok or (reason := _check_quote(sym, quote, now, look)):  # with no second source, an exit still goes
        return {"refused": [reason]}
    if blocked := guardrails.active_blocks(cfg or guardrails.load(), now.date()).get(sym):
        return {"refused": [f"{sym} is blocked ({blocked}); its stop still stands"]}
    if any(o["key"] == sym and o["state"] == "open" for o in paper.load(at.paper)["orders"]):
        paper.cancel(sym, at.paper)
    res = paper.order(sym, "sell", pos["qty"], "market", quotes={sym: quote}, path=at.paper, cfg=cfg)
    if "fill" not in res:  # still held: the next `exits` puts the stop back
        return {"refused": [res["refused"]]}
    return _sold(sym, res["fill"], why, at)


@contextlib.contextmanager
def _all_or_nothing(at: Places):
    """Puts the paper account, the plans and the logs of a trade back as they were when anything in here raises."""
    files = [at.paper, at.plans, at.journal, *(at.logs / f"{n}.jsonl" for n in ("wash_sales", "graveyard"))]
    before = {f: f.read_bytes() if f.exists() else None for f in files}
    try:
        yield
    except BaseException:
        for f, was in before.items():
            f.unlink(missing_ok=True) if was is None else f.write_bytes(was)
        raise


class _Refused(Exception):
    pass


def swap(quotes: dict[str, tuple[float, float]], now: datetime, at: Places | None = None, look: Look | None = None,
         cfg: dict | None = None) -> dict:
    """Do today's swap in one step: sell the holding, then buy the pick the reviewer chose for it, with every check a buy
    has. When either is refused, nothing happened and the holding stays."""
    at, look = at or Places(), look or Look()
    _paper_on(at)
    r = next((r for r in load("reviews", at) if r["date"] == now.date().isoformat() and r["verdict"] == "swap"), None)
    if not r:
        raise ValueError("today's review asked for no swap")
    old, new, held = r["symbol"], r["for"], paper.load(at.paper)["positions"]
    if new in held:
        raise ValueError(f"{new} is held already")
    if old not in held:
        raise ValueError(f"{old} was sold already, so there's room: `fp buy {new}`")
    ok, why = guardrails.window({"side": "buy"}, now)
    if not ok:
        raise ValueError(why)
    if missing := [s for s in (old, new) if s not in quotes]:
        raise ValueError(f"{', '.join(missing)}: {NO_QUOTE}")
    try:
        with _all_or_nothing(at):
            sold = sell(old, quotes[old], now, at, look, cfg, f"swapped for {new}: {r['why']}")
            if "refused" in sold:
                raise _Refused(old, sold["refused"])
            bought = buy(new, quotes[new], now, at, look, cfg, swapped=True)
            if "refused" in bought:
                raise _Refused(new, bought["refused"])
    except _Refused as e:
        return {"refused": e.args[1], "by": e.args[0], "still_held": old}
    return {**sold, **bought}


def _silent(bars: dict, since: str, today: date) -> str | None:
    """The last day a held stock had a price, when that's too long ago: halted, bought out or delisted. Else None."""
    seen = max([since, *bars])
    return seen if sessions.between(date.fromisoformat(seen), today) > 2 else None


def run_exits(quotes: dict[str, tuple[float, float]], now: datetime, at: Places | None = None,
              look: Look | None = None, cfg: dict | None = None) -> dict:
    """Every open position, safe to run at any time and to run again: apply splits, fill the safety stops the days'
    bars touched, put back a missing stop, raise the stops once a session is over, sell what's due (it needs a quote for
    each; without one it's listed in `sell_now`, so the reviewer can answer first). Before the open it sells nothing."""
    at, look = at or Places(), look or Look()
    _paper_on(at)
    today, did, sell_now, held, marks = now.date(), [], {}, [], {}
    opened_today = not sessions.is_session(today) or now.strftime("%H:%M") >= guardrails.SESSION_OPEN
    can_sell = guardrails.window({"side": "sell"}, now)[0]
    for plan in _plans(at):
        sym, since = plan["symbol"], date.fromisoformat(plan["opened"][:10])
        if sym not in paper.load(at.paper)["positions"]:
            exits.close(sym, "no position behind it", at.plans)
            did.append(f"{sym}: closed a plan with no position")
            continue
        row: dict = {"symbol": sym, "sessions": sessions.between(since, today)}
        held.append(row)
        bars = {}
        if opened_today:
            try:
                bars = {d: b for d, b in look.daily(sym, since).items() if d >= since.isoformat()}
            except Exception as e:
                row["no_prices"] = f"{type(e).__name__}: {e}"[:200]
        highest = max((b["close"] for b in bars.values()), default=0)
        if bars:
            marks[sym] = (bars[max(bars)]["close"],) * 2
        bars.pop(since.isoformat(), None)  # that day's low and open came before the buy
        for d in sorted(bars):
            if bars[d]["split"] and d not in plan.get("splits", []):
                paper.split(sym, bars[d]["split"], at.paper)
                plan = exits.split(sym, bars[d]["split"], d, at.plans)
                did.append(f"{sym}: split {bars[d]['split']:g} for 1")
        hit = next((d for d in sorted(bars) if bars[d]["low"] <= exits.stop_on(plan, d)), None)
        resting = any(o["key"] == sym and o["state"] == "open" and o["type"] == "stop_market"
                      for o in paper.load(at.paper)["orders"])
        if not resting and can_sell:
            got = _rest_stop(sym, plan["stop"], at, cfg)
            resting = "refused" not in got
            did.append(f"{sym}: put its safety stop back" if resting else f"{sym}: no safety stop, {got['refused']}")
        if hit and resting:
            fill = paper.fill_stop(sym, min(exits.stop_on(plan, hit), bars[hit]["open"]), at.paper)
            did.append(_sold(sym, fill, f"safety stop on {hit}", at, date.fromisoformat(hit)))
            held.remove(row)
            marks.pop(sym, None)
            continue
        if not sessions.is_session(today) or sessions.minutes_to_close(now) < 0:  # every close seen is final
            tight = highest >= plan["price"] * (1 + TIGHT_AFTER_PCT / 100)
            stop = round(highest * (1 - (TIGHT_STOP_PCT if tight else STOP_PCT) / 100), 2)
            if stop > plan["stop"]:
                _raise(sym, stop, f"{TIGHT_STOP_PCT if tight else STOP_PCT:g}% below the highest close, {highest:g}", now, at)
                did.append(f"{sym}: raised its stop to {stop:g}")
        if opened_today and (seen := _silent(bars, since.isoformat(), today)):
            row.setdefault("no_prices", f"none since {seen}: halted, bought out or delisted?")
        er = _report(plan, look, at)
        why = exits.due(plan, today, None if er and plan.get("read") and _already_out(plan["read"], er, at) else er)
        if why and can_sell and sym in quotes:
            res = sell(sym, quotes[sym], now, at, look, cfg,
                       f"held {row['sessions']} sessions" if "HOLD_DONE" in why else "reports before the next close")
            did.append({"symbol": sym, **res})
            if "sold" in res:
                held.remove(row)
                marks.pop(sym, None)
                continue
        elif why:
            sell_now[sym] = why
    account = paper.status(marks, at.paper)
    orphans = sorted(set(account["positions"]) - {p["symbol"] for p in _plans(at)})
    return {"did": did, "sell_now": sell_now, "held": held, "value": account["value"], "cash": account["cash"],
            **({"no_plan": orphans} if orphans else {})}


def log_day(now: datetime, at: Places | None = None, look: Look | None = None) -> dict:
    """After the close: the exits, then one row for the account's day, once."""
    at, today = at or Places(), now.date()
    got = run_exits({}, now, at, look)
    if not sessions.is_session(today) or sessions.minutes_to_close(now) > 0:
        return {**got, "logged": None, "note": "no session closed today yet"}
    if not any(r["date"] == today.isoformat() for r in load("account", at)):
        _append("account", [{"date": today.isoformat(), "value": got["value"], "cash": got["cash"],
                             "open": len(got["held"])}], at)
    return {**got, "logged": today.isoformat()}
