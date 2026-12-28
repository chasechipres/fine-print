"""Does the strategy work, and which agent helps? What every stock the agents looked at did next, bought or not. Measurement
only: nothing here places an order.

Every stock the finder named and every saved read is followed from its day's close for 5 and 20 sessions, less SPY's
move over the same time (adjusted daily closes, before costs). Each decision is followed too, from the close of the day it
was made, so a stock bought a day after its read isn't credited with that day. So a pick is always scored at 20 sessions, however long
it was really held. Early sales and swaps are followed from the sale to the end of their planned hold, and a holding
whose 20 sessions were up for 10 more, extended or not. Rows go to private/logs/followed.jsonl once each and are never
rewritten. Each finished trade also gets a row in trades.jsonl: what it made, and what the same buy would have made with
the first stop left where it was, and with no stop at all, both sold at 20 sessions.

`summary` compares, each time over 20 sessions:

    finder    what it chose to have read against what it left out, and against `strategy.CONTROL` random stocks from the same
              day's feed (`against_chance`); and each news source
    reader    its materiality scores, and the fixed rule the bot used before the agents (`old_rule`)
    decider   its buys against the stocks it passed on, how its chances turned out, and how many decisions each model made.
              `weak_picks` are the passes that were bought because a day had nothing better: they count as passes here.
              `second_look` are the buys decided after the day's first round left too few, and `bought` the buys the
              account really made (code refuses some)
    second    the stocks where the decider and the second opinion agreed and where they didn't. Only the decider's
              answer was traded
    reviewer  what the stocks it sold or swapped out did next (below 0: selling helped), and the ones it extended,
              and how its chances for those turned out
    exits     the finished trades against a fixed stop and against just holding, and the ones that hit a stop alone

One question was fixed before the first result: do the decider's buys beat what it passed on? It passes when the 95%
interval of the difference is above 0 and the buys beat SPY after COST_PCT a side, on MIN_BUYS finished buys over
MIN_WEEKS weeks. Everything else is a look around: with this many lines, one or two look good by luck. The interval
resamples whole weeks, because stocks bought days apart live through the same market.

The finder, reader, decider and second lines count only what was done under the current rules (reads.RULES): answers to a
different question, or to different facts, are another test. Everything is still followed, and `every` counts it all.
"""

import math
import random
import statistics
from collections import Counter
from datetime import date, datetime, timedelta

from . import exits, paper, reads, sessions, strategy

HORIZONS = (5, strategy.HOLD)
COST_PCT = 0.25
MIN_BUYS, MIN_WEEKS = 60, 12
MIN_GROUP = 10            # a smaller group shows its mean without an interval
WAIT = 5                  # sessions to wait for a missing price before taking the last one there is
RUNS, SEED = 5_000, 7
LONG_CATALYSTS = ("earnings", "guidance", "contract", "fda", "product")


def old_rule(read: dict, facts: dict | None = None) -> bool:
    """The fixed rule that picked the stocks before the agents. It decides nothing now: it's the yardstick for
    whether an agent's judgment beats a checklist. facts: the stock's move and size as code measured them; an older read
    carries its own."""
    cat, gap, cap = read["catalyst_type"], read.get("gap_pct"), read.get("market_cap_b")
    if facts and "gap_pct" not in read:
        gap, cap = facts.get("price", {}).get("since_the_news_pct"), facts.get("company", {}).get("marketCap")
        cap = cap and cap / 1e9
    size = read.get("dollar_size_usd") is not None or read.get("dollar_size_stated") is True
    return (cat in LONG_CATALYSTS and read["is_new"] is True and read["materiality"] >= 3
            and read["gap_fits_news"] in ("under", "fits") and not read["red_flags"] and read["confidence"] >= 0.5
            and (read.get("challenge") or {}).get("verdict") != "broken"
            and (cat != "contract" or size)
            and (cat != "earnings" or read["quality"] in ("operational", "mixed"))
            and gap is not None and gap >= (2.0 if cap is not None and cap >= 10 else 4.0))


def followed(at: strategy.Places | None = None) -> dict[str, tuple[str, str, tuple[int, ...]]]:
    """Everything to follow: {id: (symbol, from this day's close, for these many sessions)}."""
    at = at or strategy.Places()
    out = {r["id"]: (r["ticker"], r["id"][:10], HORIZONS) for r in reads.all_reads(at.reads)}
    for f in strategy.load("finds", at):
        out.setdefault(f"{f['date']}/{f['symbol']}", (f["symbol"], f["date"], HORIZONS))
    for c in strategy.load("control", at):
        out[f"{c['date']}/{c['symbol']}#control"] = (c["symbol"], c["date"], (strategy.HOLD,))
    for d in strategy.load("decisions", at):
        out[f"{d['read']}#decided"] = (d["symbol"], d["date"], (strategy.HOLD,))
    for r in strategy.load("reviews", at):
        if r["verdict"] == "keep" or r["sessions_left"] is None:
            continue
        up = r["sessions_left"] <= 0
        left = (strategy.EXTEND if up else r["sessions_left"],)
        tag = "extended" if r["verdict"] == "extend" else "not_extended" if up else "sold"
        out[f"{r['date']}/{r['symbol']}#{tag}"] = (r["symbol"], r["date"], left)
        if r["verdict"] == "swap":
            out[f"{r['date']}/{r['for']}#in"] = (r["for"], r["date"], left)
    return out


def run(now: datetime, at: strategy.Places | None = None, look: strategy.Look | None = None) -> dict:
    """Log every result whose last close is in and that isn't logged yet."""
    at, look = at or strategy.Places(), look or strategy.Look()
    today = now.date() if sessions.minutes_to_close(now) < 0 else sessions.before(now.date())
    done = {(r["id"], r["sessions"]) for r in strategy.load("followed", at)}
    todo: dict[str, list] = {}
    for rid, (sym, day, horizons) in followed(at).items():
        start = date.fromisoformat(day)
        start = start if sessions.is_session(start) else sessions.after(start, 1)
        for h in horizons:
            if (rid, h) not in done and sessions.after(start, h) <= today:
                todo.setdefault(sym, []).append((rid, start.isoformat(), sessions.after(start, h).isoformat(), h))
    if not todo:
        return {"logged": 0}
    first = date.fromisoformat(min(d for rows in todo.values() for _, d, _, _ in rows)) - timedelta(days=1)
    try:
        spy = look.daily("SPY", first)
    except Exception as e:
        return {"logged": 0, "note": f"no SPY prices ({type(e).__name__}); the next run tries again"}
    rows, failed = [], []
    for sym, wanted in sorted(todo.items()):
        try:
            bars = look.daily(sym, first)
        except Exception:
            bars = {}
        for rid, day, end, h in wanted:
            if day not in spy or end not in spy:
                continue
            got = max((d for d in bars if day <= d <= end), default=None)
            if (day not in bars or got != end) and sessions.between(date.fromisoformat(end), today) < WAIT:
                failed.append(sym)
                continue  # Yahoo is late or down; after WAIT sessions it really has stopped, and keeps its last close
            ret = None if got is None or day not in bars else round(
                (bars[got]["adj"] / bars[day]["adj"] - spy[end]["adj"] / spy[day]["adj"]) * 100, 3)
            rows.append({"id": rid, "sessions": h, "vs_spy_pct": ret})
    strategy._append("followed", rows, at)
    return {"logged": len(rows), **({"price_lookup_failed": sorted(set(failed))} if failed else {})}


def trades(now: datetime, at: strategy.Places | None = None, look: strategy.Look | None = None) -> dict:
    """Log each finished trade once its 20 sessions are over, next to the two simpler ways out (see the top)."""
    at, look = at or strategy.Places(), look or strategy.Look()
    today = now.date() if sessions.minutes_to_close(now) < 0 else sessions.before(now.date())
    done = {(r["symbol"], r["opened"]) for r in strategy.load("trades", at)}
    closed = paper.load(at.paper).get("closed", []) if at.paper.exists() else []
    rows, failed = [], []
    for p in exits.load(at.plans):
        key = (p["symbol"], p["opened"][:10])
        pos = next((c for c in closed if (c["key"], c["opened"][:10]) == key), None)
        end = sessions.after(date.fromisoformat(key[1]), strategy.HOLD)
        if not p.get("hold") or not pos or key in done or end > today:
            continue
        try:
            bars = look.daily(p["symbol"], date.fromisoformat(key[1]))
        except Exception:
            bars = {}
        days = [d for d in sorted(bars) if key[1] < d <= end.isoformat()]
        if not days:
            failed.append(p["symbol"])
            continue
        entry = p["price"]
        for d, b in bars.items():  # a split since the plan closed changed Yahoo's prices, not the plan's
            if b["split"] and d > key[1] and d not in p.get("splits", []):
                entry /= b["split"]
        stop = entry * (1 - strategy.STOP_PCT / 100)
        hit = next((d for d in days if bars[d]["low"] <= stop), None)
        held = bars[days[-1]]["close"]
        rows.append({"symbol": p["symbol"], "opened": key[1], "closed": p["closed"][:10], "why": p["close_reason"],
                     "sessions": sessions.between(date.fromisoformat(key[1]), date.fromisoformat(p["closed"][:10])),
                     "pct": round(pos["realized"] / pos["cost_sold"] * 100, 2),
                     "fixed_stop_pct": strategy._pct(min(stop, bars[hit]["open"]) if hit else held, entry),
                     "just_held_pct": strategy._pct(held, entry)})
    strategy._append("trades", rows, at)
    return {"logged": len(rows), **({"price_lookup_failed": failed} if failed else {})}


def _ways_out(rows: list[dict]) -> dict:
    return {"n": len(rows), **{k: round(statistics.fmean(r[k] for r in rows), 2) if rows else None
                               for k in ("pct", "fixed_stop_pct", "just_held_pct")}}


# ---- the comparison

def difference(rows: list[tuple[str, bool, float]], runs: int = RUNS) -> dict | None:
    """The mean of the picked values less the mean of the rest, with a 95% interval from resampling whole weeks. rows:
    (day, picked, value). None when either side is empty."""
    weeks: dict[tuple, list[float]] = {}
    for day, picked, v in rows:
        w = weeks.setdefault(date.fromisoformat(day).isocalendar()[:2], [0, 0.0, 0, 0.0])
        w[0 if picked else 2] += 1
        w[1 if picked else 3] += v

    def diff(ws):
        a, x, b, y = (sum(c) for c in zip(*ws))
        return x / a - y / b if a and b else None

    if not weeks or diff(weeks.values()) is None:
        return None
    rng, pool = random.Random(SEED), list(weeks.values())
    draws = sorted(d for d in (diff(rng.choices(pool, k=len(pool))) for _ in range(runs)) if d is not None)
    return {"diff_pct": round(diff(weeks.values()), 2),
            "range_95": [round(draws[int(q * len(draws))], 2) for q in (0.025, 0.975)]}


def _group(rows: list[tuple[str, bool, float]]) -> dict:
    """One group (the rows marked True) against the rest."""
    mine = [v for _, picked, v in rows if picked]
    return {"n": len(mine), "vs_spy_pct": round(statistics.fmean(mine), 2) if mine else None,
            "beat_spy": round(sum(v > 0 for v in mine) / len(mine), 2) if mine else None,
            "against_the_rest": difference(rows) if len(mine) >= MIN_GROUP else None}


def _chance_score(chances: list[tuple[float, bool]]) -> float | None:
    """How far the chances were from what happened, squared: 0.25 is what always saying 50% scores, and lower is better."""
    return round(statistics.fmean((p - won) ** 2 for p, won in chances), 3) if chances else None


def _verdict(g: dict, weeks: int) -> str:
    if g["n"] < MIN_BUYS or weeks < MIN_WEEKS or not g["against_the_rest"]:
        return f"too early: {g['n']} of {MIN_BUYS} finished buys, {weeks} of {MIN_WEEKS} weeks"
    lo, hi = g["against_the_rest"]["range_95"]
    if lo > 0:
        return "the picks add something" if g["vs_spy_pct"] > 2 * COST_PCT else "better than its passes, but not after costs"
    return "worse than what it passed on" if hi < 0 else "no difference shown"


def account(at: strategy.Places | None = None, look: strategy.Look | None = None) -> dict:
    """The paper account against SPY over the logged days: both returns, and the alpha (what's left of its daily return
    after the part SPY explains) with its t-stat, where 2 is about the edge of luck for one idea."""
    rows = strategy.load("account", at)
    if len(rows) < 3:
        return {"days": len(rows)}
    spy = (look or strategy.Look()).daily("SPY", date.fromisoformat(rows[0]["date"]))
    rows = [r for r in rows if r["date"] in spy]
    pairs = [(spy[b["date"]]["adj"] / spy[a["date"]]["adj"] - 1, b["value"] / a["value"] - 1)
             for a, b in zip(rows, rows[1:])]
    n, mx, my = len(pairs), *(statistics.fmean(c) for c in zip(*pairs))
    sxx = sum((x - mx) ** 2 for x, _ in pairs)
    beta = sum((x - mx) * (y - my) for x, y in pairs) / sxx if sxx else 0.0
    a = my - beta * mx
    s2 = sum((y - a - beta * x) ** 2 for x, y in pairs) / (n - 2) if n > 2 else 0.0
    se = math.sqrt(s2 * (1 / n + (mx * mx / sxx if sxx else 0.0)))
    return {"days": len(rows), "return_pct": round((rows[-1]["value"] / rows[0]["value"] - 1) * 100, 2),
            "spy_pct": round((spy[rows[-1]["date"]]["adj"] / spy[rows[0]["date"]]["adj"] - 1) * 100, 2),
            "beta": round(beta, 2), "alpha_a_year_pct": round(a * 252 * 100, 1),
            "alpha_t": round(a / se, 2) if se > 1e-12 else None}


def summary(at: strategy.Places | None = None, look: strategy.Look | None = None, every: bool = False) -> dict:
    """The account against SPY, then each agent's choices against the ones it didn't make, under the current rules. every:
    under earlier rules too."""
    at = at or strategy.Places()
    now = lambda rows: {i: r for i, r in rows.items() if every or r.get("rules") == reads.RULES}
    by = now({r["id"]: r for r in reads.all_reads(at.reads)})
    finds = now({f"{f['date']}/{f['symbol']}": f for f in strategy.load("finds", at)})
    drawn = now({f"{c['date']}/{c['symbol']}#control": c for c in strategy.load("control", at)})
    every_decision = {d["read"]: d for d in strategy.load("decisions", at)}
    decided = now(every_decision)
    log = strategy.load("followed", at)
    rows = {(r["id"], r["sessions"]): r["vs_spy_pct"] for r in log if r["vs_spy_pct"] is not None}
    ret = {i: v for (i, h), v in rows.items() if h == strategy.HOLD and "#" not in i}
    table = lambda ids, test, of=ret: [(i[:10], test(i), of[i]) for i in ids]
    found, read = ([i for i in ret if i in d] for d in (finds, by))
    scored = {i.removesuffix("#decided"): v for (i, _), v in rows.items() if i.endswith("#decided")}
    judged = {i: v for i, v in scored.items() if i in decided}
    bought = {p.get("read") for p in exits.load(at.plans) if not p.get("close_reason", "").startswith("never bought")}
    said = lambda i: "pass" if decided[i].get("weak") else decided[i]["verdict"]  # what the agent answered
    buys = _group(table(judged, lambda i: said(i) == "buy", judged))
    weeks = len({date.fromisoformat(i[:10]).isocalendar()[:2] for i in judged if said(i) == "buy"})
    chances = [(decided[i]["p_beats_spy"], v > 0) for i, v in judged.items()]
    ended = {i: v for (i, _), v in rows.items() if "#" in i and not i.endswith("#decided")}
    again = [(r["p_beats_spy"], ended[i] > 0) for r in strategy.load("reviews", at) if "p_beats_spy" in r
             for i in [f"{r['date']}/{r['symbol']}#{'extended' if r['verdict'] == 'extend' else 'not_extended'}"] if i in ended]
    both = {i: (said(i), decided[i]["other"]["verdict"]) for i in judged
            if decided[i].get("other") and decided[i]["agent"] == strategy.AGENTS[0]}
    ways = strategy.load("trades", at)
    measured = {f["read"]: f for f in reversed(strategy.load("facts", at))}  # the first look at each
    picked = [i for i in found if finds[i]["picked"]]
    return {
        "account": account(at, look),
        "rules": "all" if every else reads.RULES,
        "decider": {"verdict": _verdict(buys, weeks), "buys": buys,
                    "second_look": _group(table(judged, lambda i: said(i) == "buy" and bool(decided[i].get("second_look")), judged)),
                    "bought": _group(table(judged, lambda i: said(i) == "buy" and i in bought, judged)),
                    "under_earlier_rules": len(every_decision) - len(decided),
                    "weak_picks": _group([(i[:10], bool(decided[i].get("weak")), v) for i, v in judged.items()]),
                    "chance_score": _chance_score(chances),
                    "decisions_by_model": dict(Counter(" + ".join(d.get("models") or []) or "unknown" for d in decided.values()))},
        "second_opinion": {name: _group([(i[:10], True, judged[i]) for i, v in both.items() if v == pair]) for name, pair in (
            ("both_buy", ("buy", "buy")), ("only_the_decider_buys", ("buy", "pass")),
            ("only_the_second_buys", ("pass", "buy")), ("both_pass", ("pass", "pass")))},
        "reader": {"old fixed rule": _group(table(read, lambda i: old_rule(by[i], measured.get(i)))),
                   **{f"materiality {m}": _group(table(read, lambda i, m=m: by[i]["materiality"] == m))
                      for m in range(1, 6) if any(by[i]["materiality"] == m for i in read)}},
        "finder": {"chosen": _group(table(found, lambda i: finds[i]["picked"])),
                   "against_chance": _group([(i[:10], True, ret[i]) for i in picked] + [
                       (i[:10], False, v) for i, v in ended.items() if i.endswith("#control") and i in drawn
                       and not finds.get(i.removesuffix("#control"), {}).get("picked")]),
                   **({"wider_search": _group(table(picked, lambda i: bool(finds[i].get("wider"))))}
                      if any(finds[i].get("wider") for i in picked) else {}),
                   **{s: _group(table(picked, lambda i, s=s: finds[i]["source"] == s))
                      for s in strategy.SOURCES if any(finds[i]["source"] == s for i in picked)}},
        "reviewer": {**{tag: _group([(i[:10], True, v) for i, v in ended.items() if i.endswith("#" + tag)])
                        for tag in ("sold", "in", "extended", "not_extended")}, "chance_score": _chance_score(again)},
        "exits": {"all": _ways_out(ways), "stopped_out": _ways_out([r for r in ways if r["why"].startswith("safety stop")]),
                  "held_past_20": _ways_out([r for r in ways if r["sessions"] > strategy.HOLD])},
        "still_running": len(followed(at)) - len(ret) - len(scored) - len(ended),
        "never_priced": sum(r["vs_spy_pct"] is None for r in log)}
