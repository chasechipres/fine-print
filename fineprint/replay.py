"""Two of the strategy books on past prices: could steady or bounce be thrown out now, instead of after months of live days?
Measurement only: no orders, nothing written to private/, and the live books and their logs don't read it.

It runs the live books' own code (books.steady_day, books.hold_day, books.drop_calls), so the rules, sizes and costs are the
ones in books.py. drift isn't here because its choices are Claude's reading, and a model may remember how old news turned
out; gamma isn't because past option chains cost money.

Everything from here to the code was written on 2026-12-26, before any result of this replay was seen.

steady    The book as it is, on SPY from Yahoo, a day at a time.
    period    judged on 1993 to 2018. 2019 on is kept aside for one final check. When the book was picked, its idea had been
              tried on the S&P 500 from 1999 to 2018, so only 1993 to 1998 and the final check are new to us. The S&P 500
              index before SPY existed (no dividends) is shown for context and never judged
    fail      alpha against SPY of 0 or less
    pass      alpha's t-stat above the live books' bar (quant.tries_bar), and a smaller worst fall than SPY held at the
              book's own average weight

bounce    Buys drops of 10% or more that nothing in the news explains, at the next close, and holds 20 sessions.
    drops     replaydata.py: the live scan's filters on US stocks from 2016, gone ones included, the 8 biggest a day
    news      stands in for Claude's check, because a model asked today may know what happened next. A drop is explained
              (`found`, the control book) when one of these is there by 16:20 ET that day:
                a headline tagged with at most MAX_TAGS tickers, that isn't only about the price move (NOISE)
                a filing (replaydata.FORMS) dated from the session before through that day: earnings come as an 8-K
                SPY itself down MARKET_DROP_PCT or more that day
              Otherwise it's `none`, the bounce book. A stock the headlines never cover is `unchecked` and left out
    period    judged on drops from March 2016 to mid-November 2022. 2023 on is kept aside for one final check
    fail      one of: the book's alpha is 0 or less; its drops don't beat SPY after costs; they don't beat the explained ones
    pass      all of: alpha's t-stat above the bar; the 95% interval of unexplained less explained drops above 0; and the
              drops still beat SPY when every stock that stopped trading mid-hold loses DELISTING_LOSS_PCT more
    can't say fewer than MIN_TRADES on either side, or fewer than MIN_GONE_PCT of the drops in stocks that are gone today:
              the failures would be missing, and that flatters buying what fell

Anything between a fail and a pass is "not shown". The final check opens only with `--final`, once, and not after a fail: it
holds if the same numbers are above 0 there too. Luck still counts: an idea with no edge can avoid a fail up to half the time,
and a small real one can fail, so:

    a fail    stops the idea, as a plain rule. For bounce it can't say that Claude's reading adds nothing, only that this
              rough stand-in for it doesn't, unless the explained drops lose as well
    a pass    doesn't prove it. The past is easier to trade than the present (fills at the close, known tickers, costs that
              may be too low for a stock in free fall), so the live books still decide

A changed rule is a new test: change the constants and the old result no longer counts.
"""

import json
import re
import statistics
from datetime import datetime
from pathlib import Path

from . import books, outcomes, replaydata
from .quant import tries_bar

STEADY = {"judged": ("1993-03-01", "2018-12-31"), "final": ("2019-01-01", "2026-12-24")}
STEADY_PARTS = {"judged": {"1993-1998 (new to us)": ("1993", "1999"), "1999-2008": ("1999", "2009"),
                           "2009-2018": ("2009", "2019")},
                "final": {"2019-2022": ("2019", "2023"), "2023-2026": ("2023", "2027")}}
CONTEXT = {"1928-1949": ("1928", "1950"), "1950-1992": ("1950", "1993")}
# bounce: the first and last drop, then the last session. Trades from the last drop are over by then
BOUNCE = {"judged": ("2016-03-01", "2022-11-15", "2022-12-30"), "final": ("2023-01-03", "2026-11-06", "2026-12-24")}
BOUNCE_PARTS = {"judged": {"2016-2018": ("2016", "2019"), "2019-2020": ("2019", "2021"), "2021-2022": ("2021", "2023")},
                "final": {"2023-2024": ("2023", "2025"), "2025-2026": ("2025", "2027")}}
MAX_TAGS = 3
NOISE = re.compile(r"\b(halt(s|ed)?|resum(e|es|ed|ption)|circuit breaker|52[- ]week low|movers|losers|"
                   r"unusual(ly)? (options|volume)|option (alert|activity))\b", re.I)
MARKET_DROP_PCT = 3.0
DELISTING_LOSS_PCT = 55.0  # Shumway and Warther (1999), for Nasdaq stocks delisted for failing
MIN_TRADES = 200
MIN_GONE_PCT = 25.0  # about half of the common stocks listed at some point in 2016-2026 are gone (docs/strategy.md)


# ---- steady

def steady_rows(spy: dict[str, float], first: str, last: str) -> list[dict]:
    """The steady book from the first session on or after `first` through `last`, starting with books.START_CASH."""
    days = [d for d in sorted(spy) if d <= last]
    rows, prev = [], None
    for i, day in enumerate(days):
        if day < first or i <= books.VOL_DAYS:
            continue
        near = {d: spy[d] for d in days[i - books.VOL_DAYS - 1:i + 1]}
        ret = spy[day] / spy[days[i - 1]] - 1
        prev = books.steady_day(prev, day, ret, near)
        rows.append({"date": day, "spy_ret": ret if rows else 0.0, **prev})
    return rows


def book_stats(rows: list[dict]) -> dict:
    """A book against SPY, as `fp books summary` counts it, and against SPY held at the book's average weight."""
    rets, spy = [r["ret"] for r in rows], [r["spy_ret"] for r in rows]
    weight = statistics.fmean(r["exposure"] for r in rows)
    return {"days": len(rows), **books._curve(rets), **books.alpha(rets, spy), "average_weight": round(weight, 2),
            "spy": books._curve(spy), "spy_at_that_weight": books._curve([weight * r for r in spy])}


def parts(rows: list[dict], spans: dict) -> dict:
    """book_stats by sub-period, leaving out the ones with too few days for a t-stat."""
    out = {}
    for name, (lo, hi) in spans.items():
        mine = [r for r in rows if lo <= r["date"] < hi]
        if len(mine) > 60:
            s = book_stats(mine)
            out[name] = {k: s[k] for k in ("days", "total_pct", "max_drawdown_pct", "alpha_year_pct", "alpha_t")}
    return out


def steady_verdict(s: dict, bar: float) -> str:
    if s["alpha_t"] is None:
        return "can't say: not enough days"
    if s["alpha_t"] <= 0:
        return "fail"
    calmer = s["max_drawdown_pct"] > s["spy_at_that_weight"]["max_drawdown_pct"]
    return "pass" if s["alpha_t"] > bar and calmer else "not shown"


def steady(spy: dict[str, float], stage: str = "judged", index: dict[str, float] | None = None) -> dict:
    """The steady replay for one stage. index: the S&P 500 before SPY, for the context rows."""
    bar = tries_bar(len(books.STRATEGIES))
    rows = steady_rows(spy, *STEADY[stage])
    if not rows:
        return {"verdict": "can't say: no prices"}
    s = book_stats(rows)
    out = {"since": rows[0]["date"], "through": rows[-1]["date"], "t_bar": round(bar, 2), **s,
           "parts": parts(rows, STEADY_PARTS[stage])}
    if index and stage == "judged":
        old = steady_rows(index, "1928-01-01", "1992-12-31")
        out["context_not_judged"] = parts(old, CONTEXT)
    if stage == "judged":
        return {"verdict": steady_verdict(s, bar), **out}
    return {"verdict": "held" if (s["alpha_t"] or 0) > 0 else "didn't hold", **out}


# ---- bounce

def explained(e: dict, spy_move_pct: float, filings: bool = True) -> str:
    """none, found or unchecked: the stand-in for Claude's news check on one drop. filings=False goes by headlines and the
    market alone (the same check for every stock, since a gone company can be missing from the filing index)."""
    if spy_move_pct <= -MARKET_DROP_PCT or (filings and e["filed"]) or \
            any(tags <= MAX_TAGS and not NOISE.search(text) for _, tags, text in e["headlines"]):
        return "found"
    return "none" if e["known"] else "unchecked"


def closes_of(events: list[dict], spy: dict[str, float]) -> dict[str, dict[str, float]]:
    """books' price table from the closes saved with each drop. A listed and a gone stock never share a ticker here."""
    out: dict[str, dict[str, float]] = {"SPY": spy}
    for e in events:
        out.setdefault(e["symbol"], {}).update(e["closes"])
    return out


def _rows(days: dict[str, list[dict]]) -> dict[str, list[dict]]:
    """Each day's drops as `fp books drop` logs them, saved at replaydata.CHECKED_AT."""
    return {d: [{"date": d, "at": f"{d}T{replaydata.CHECKED_AT}", "symbol": e["symbol"], "move_pct": e["move_pct"],
                 "news": e["news"]} for e in es] for d, es in days.items()}


def by_day(events: list[dict]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for e in events:
        out.setdefault(e["date"], []).append(e)
    return out


def bounce_books(events: list[dict], closes: dict, first: str, last: str) -> dict[str, list[dict]]:
    """The bounce book and its control, session by session, as `fp books run` would have logged them."""
    spy = closes["SPY"]
    days = sorted(spy)
    logged = _rows(by_day(events))
    rows: dict[str, list[dict]] = {"bounce": [], "bounce_control": []}
    prev: dict[str, dict | None] = {"bounce": None, "bounce_control": None}
    for before, day in zip(days, days[1:]):
        if not first <= day <= last:
            continue
        calls = books.drop_calls(before, day, logged.get(before, []))
        for b in rows:
            prev[b] = books.hold_day(prev[b], day, calls[b], closes)
            rows[b].append({"date": day, "spy_ret": spy[day] / spy[before] - 1 if rows[b] else 0.0, **prev[b]})
    return rows


def one_trade(e: dict, closes: dict, days: list[str]) -> dict | None:
    """What one drop made as the only holding of its own book: bought at the next close, sold by the book's rules. None when
    the stock had no price at the next close."""
    book = None
    for before, day in zip(days, days[1:]):
        call = [{"symbol": e["symbol"], "id": e["id"], "score": 0, "move": -e["move_pct"]}] if book is None else []
        book = books.hold_day(book, day, call, closes)
        if book["closed"]:
            return book["closed"][0]
        if not book["positions"]:
            return None
    return None


def trades(events: list[dict], closes: dict) -> list[dict]:
    """Every checked drop as a trade, whether or not the book had room for it: the bigger sample for bounce vs control."""
    days = sorted(closes["SPY"])
    at = {d: i for i, d in enumerate(days)}
    out = []
    for e in events:
        if e["date"] not in at:
            continue
        i = at[e["date"]]
        t = one_trade(e, {"SPY": closes["SPY"], e["symbol"]: closes[e["symbol"]]},
                      days[i:i + books.HOLD + books.STALE_EXIT + 2])
        if t:
            out.append({**t, "date": e["date"], "news": e["news"], "listed": e["listed"]})
    return out


def compare(rows: list[dict], runs: int = outcomes.RUNS) -> dict:
    """The unexplained drops against SPY and against the explained ones. The interval resamples whole months, because the
    holds overlap and the drops of one bad week move together."""
    pick, rest = ([r["vs_spy_pct"] for r in rows if r["news"] == n] for n in ("none", "found"))
    mean = lambda xs: round(statistics.fmean(xs), 2) if xs else None
    return {"trades": len(pick), "vs_spy_pct": mean(pick), "median_pct": round(statistics.median(pick), 2) if pick else None,
            "control_trades": len(rest), "control_vs_spy_pct": mean(rest),
            "less_control": outcomes.difference([(r["date"][:7], r["news"] == "none", r["vs_spy_pct"]) for r in rows], runs)}


def stressed(rows: list[dict]) -> float | None:
    """The unexplained drops' average against SPY if every stock that stopped trading mid-hold had lost DELISTING_LOSS_PCT
    more. Harsh on purpose: a buyout stops trading too."""
    got = [r["vs_spy_pct"] - ((100 + r["pct"]) * DELISTING_LOSS_PCT / 100 if "stale_since" in r else 0.0)
           for r in rows if r["news"] == "none"]
    return round(statistics.fmean(got), 2) if got else None


def bounce_verdict(book: dict, c: dict, stress: float | None, gone_pct: float, bar: float) -> str:
    if min(c["trades"], c["control_trades"]) < MIN_TRADES or book["alpha_t"] is None:
        return f"can't say: {c['trades']} unexplained and {c['control_trades']} explained drops, needs {MIN_TRADES} of each"
    if gone_pct < MIN_GONE_PCT:
        return (f"can't say: only {gone_pct}% of the drops are in stocks that are gone today, needs {MIN_GONE_PCT:g}%; "
                "the failures are missing")
    diff = c["less_control"]
    if book["alpha_t"] <= 0 or c["vs_spy_pct"] <= 0 or diff["diff"] <= 0:
        return "fail"
    return "pass" if book["alpha_t"] > bar and diff["ci95"][0] > 0 and stress > 0 else "not shown"


def bounce(events: list[dict], spy: dict[str, float], stage: str = "judged", runs: int = outcomes.RUNS) -> dict:
    """The bounce replay for one stage, from replaydata's checked drops."""
    first, last_drop, last = BOUNCE[stage]
    days = sorted(spy)
    move = {b: (spy[b] / spy[a] - 1) * 100 for a, b in zip(days, days[1:])}
    mine = [e for e in events if first <= e["date"] <= last_drop and e["date"] in move]
    if not mine:
        return {"verdict": "can't say: no drops"}
    closes = closes_of(mine, spy)

    def labelled(filings: bool) -> list[dict]:
        return [{**e, "news": explained(e, move[e["date"]], filings)} for e in mine]

    checked = labelled(True)
    used = [e for e in checked if e["news"] != "unchecked"]
    rows = trades(used, closes)
    c, stress = compare(rows, runs), stressed(rows)
    gone = round(sum(not e["listed"] for e in mine) / len(mine) * 100, 1)
    ran = bounce_books(used, closes, first, last)
    stats = {b: {**book_stats(r), **books._trades([t for x in r for t in x["closed"]])} for b, r in ran.items()}
    bar = tries_bar(len(books.STRATEGIES))
    by_size = sorted((r for r in rows if r["news"] == "none"), key=lambda r: r["pct"])
    show = lambda rs: [f"{r['id']} {r['pct']:+.0f}%" for r in rs]
    out = {"since": first, "through": last, "t_bar": round(bar, 2),
           "drops": {n: sum(e["news"] == n for e in checked) for n in ("none", "found", "unchecked")},
           "in_stocks_now_gone_pct": gone, "book": stats["bounce"], "control_book": stats["bounce_control"],
           "every_drop": c, "every_drop_if_the_dead_lost_more_pct": stress,
           "stopped_trading_mid_hold": sum("stale_since" in r for r in rows if r["news"] == "none"),
           "parts": {name: {**parts(ran["bounce"], {name: span}).get(name, {}),
                            "every_drop": compare([r for r in rows if span[0] <= r["date"] < span[1]], runs)}
                     for name, span in BOUNCE_PARTS[stage].items()},
           "looks_not_tests": {
               "only_stocks_still_listed": compare([r for r in rows if r["listed"]], runs),
               "news_from_headlines_alone": compare(trades([e for e in labelled(False) if e["news"] != "unchecked"],
                                                           closes), runs)},
           "check_by_hand": {"worst": show(by_size[:5]), "best": show(by_size[-5:])}}
    if stage == "judged":
        return {"verdict": bounce_verdict(stats["bounce"], c, stress, gone, bar), **out}
    held = (stats["bounce"]["alpha_t"] or 0) > 0 and (c["vs_spy_pct"] or 0) > 0 and \
        bool(c["less_control"]) and c["less_control"]["diff"] > 0
    return {"verdict": "held" if held else "didn't hold", **out}


# ---- the record: the final check opens once

def rules(strategy: str) -> dict:
    """The constants a result depends on, saved with it: a result under other rules is another test."""
    out = {"periods": STEADY if strategy == "steady" else BOUNCE, "bar_tries": len(books.STRATEGIES)}
    if strategy == "steady":
        out |= {k: getattr(books, k) for k in ("TARGET_VOL_PCT", "VOL_DAYS", "SPY_COST_PCT")}
    else:
        out |= {k: getattr(books, k) for k in ("SLOTS", "MAX_NEW", "HOLD", "STALE_EXIT", "COST_PCT", "MIN_DROP_PCT")}
        out |= {k: getattr(replaydata, k) for k in ("MIN_PRICE", "MIN_VOLUME", "MIN_DOLLAR_VOLUME", "PER_DAY",
                                                    "KNOWN_DAYS", "CHECKED_AT")}
        out |= {"FORMS": sorted(replaydata.FORMS), "NOISE": NOISE.pattern, "MAX_TAGS": MAX_TAGS,
                "MARKET_DROP_PCT": MARKET_DROP_PCT, "DELISTING_LOSS_PCT": DELISTING_LOSS_PCT, "MIN_TRADES": MIN_TRADES,
                "MIN_GONE_PCT": MIN_GONE_PCT}
    return json.loads(json.dumps(out))


def run(strategy: str, final: bool = False, data: Path = replaydata.DATA, daily=None, runs: int = outcomes.RUNS) -> dict:
    """One strategy's replay, logged to results.jsonl in the data folder. final: the part kept aside, once per set of rules,
    and only after a judged result that isn't a fail."""
    from datetime import date

    from . import market

    log, now_rules, stage = data / "results.jsonl", rules(strategy), "final" if final else "judged"
    past = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
    past = [r for r in past if r["strategy"] == strategy and r["rules"] == now_rules]
    if final:
        done = next((r for r in past if r["stage"] == "final"), None)
        if done:
            return {"note": f"already opened on {done['at'][:10]}; this is that result", **done["result"]}
        judged = next((r for r in reversed(past) if r["stage"] == "judged"), None)
        if not judged or judged["result"]["verdict"] not in ("pass", "not shown"):
            raise ValueError("the final check opens only after a judged result that isn't a fail: "
                             + (f"this one is \"{judged['result']['verdict']}\"" if judged else f"run `fp replay {strategy}`"))
    if strategy == "steady":
        daily = daily or market.daily_closes
        result = steady(daily("SPY", date(1993, 1, 1)), stage,
                        None if final else daily("^GSPC", date(1927, 11, 1)))
    else:
        path = data / "checked.json"
        if not path.exists():
            raise ValueError("no drops yet: run `fp replay fetch` first")
        result = bounce(json.loads(path.read_text(encoding="utf-8")),
                        json.loads((data / "spy.json").read_text(encoding="utf-8")), stage, runs)
    data.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"at": datetime.now().isoformat(timespec="seconds"), "strategy": strategy, "stage": stage,
                            "rules": now_rules, "result": result}) + "\n")
    return result
