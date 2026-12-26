"""Did the reads predict anything? What each read's stock did next, traded or not. Measurement only: nothing here places,
plans or sizes an order, and no gate, size or exit reads it.

`fp calibrate` can only score reads a trade cited, and almost none are. `fp outcomes` scores every read against the same
thing, the stock's own move, so the ones the gate turned down are the comparison:

    ret       the stock's return from the read day's 9:30 open to that day's close (day0), the next session's (day1) and
              the fifth one after (day5), less SPY's over the same time. The gap itself is over by 9:30, so it's not in
              here. Adjusted daily prices (Yahoo)
    breakout  the 9:30 breakout replayed on every read, not only on passing ones: gate.orb's trigger, limit, stop and
              target on the day's 1-minute bars, the stop to the entry price after 1R, out by gate.SAME_DAY_EXIT. In
              stock R after SLIPPAGE_PCT a side. A bar that touches both levels counts as the stop. A stock already past
              the limit when the trigger comes is missed, as in the playbook

A read is logged to private/logs/outcomes.jsonl once, when its day5 close is in: outcomes only. The groups are worked out
from the saved reads when `--summary` runs, with today's rules on every read, so one frozen rule is judged on the whole
sample (each read also says which rules were in force: gate.RULES).

The question was written down before the first result, so it can't be picked to fit one:

    primary   do reads that pass the drift rule (books.is_drift: real, new, not already priced in, materiality 3 or more)
              beat every other gapper over the next five sessions?
    passes if the 95% interval of the difference is above 0, and those reads made money against SPY after COST_PCT a side
    needs     MIN_READS reads over MIN_DAYS days, with MIN_TOP of them passing the rule. Before that: "too few"

The rule was written after its author had seen how some of the December reads turned out (the weekly reviews), which can
only flatter it on those days. So the primary question is answered twice: on every read, and on the reads since
CLEAN_SINCE. The second answer is the one to act on.

The interval is a bootstrap over days, not reads: stocks gapping on one morning move together, so a day is one draw. Every
other line in the summary is a look around, not a test. With this many lines, one or two will look good by luck.
"""

import json
import random
import statistics
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from . import books, gate, moves, paths, reads

LOG = paths.LOGS / "outcomes.jsonl"
HORIZONS = {"day0": 0, "day1": 1, "day5": 5}  # sessions after the read's day
PRIMARY = "day5"
COST_PCT = 0.25       # a side, as in books.py
SLIPPAGE_PCT = 0.25   # a side, on the replayed breakout
MIN_READS, MIN_TOP, MIN_DAYS = 150, 30, 20
CLEAN_SINCE = "2026-12-28"  # the drift rule was written on 2026-12-26: from here on it has seen none of the results
MIN_GROUP = 10  # a smaller group shows its numbers without an interval: resampling a handful finds "effects" in noise
FAIR_RATIO = 0.8  # a move's mean size over its standard deviation: sqrt(2 / pi)
RUNS = 5_000
SEED = 7
MINUTE_BARS_DAYS = 30  # Yahoo keeps 1-minute bars this long: until then a day without any is retried
NEGATIVE_FLAGS = {"dilution", "pending_offering", "going_concern"}
OPEN, SETTLED = "09:30", "16:05"  # ET


def _hhmm(b: dict) -> str:
    return b["start"].strftime("%H:%M")


def breakout(bars: list[dict]) -> dict:
    """The 9:30 breakout on one session's 1-minute bars ({"start": ET datetime, "high", "low", "close"[, "open"]})."""
    bars = sorted(bars, key=lambda b: b["start"])
    range_end = (datetime.strptime(OPEN, "%H:%M") + timedelta(minutes=gate.ORB_MINUTES)).strftime("%H:%M")
    opening = [b for b in bars if OPEN <= _hhmm(b) < range_end]
    if not opening:
        return {"status": "no_data"}
    try:
        lv = gate.orb(max(b["high"] for b in opening), min(b["low"] for b in opening))
    except ValueError:  # a range with no width
        return {"status": "no_range"}
    entry = stop = None
    last = opening[-1]["close"]
    for b in bars:
        if not range_end <= _hhmm(b) < gate.SAME_DAY_EXIT:
            continue
        o = b["open"] if b.get("open") is not None else last  # Yahoo's bars carry no open
        last = b["close"]
        if entry is None:
            if _hhmm(b) >= gate.ENTRY_CUTOFF:
                return {"status": "no_trigger"}
            if o > lv["entry_limit"]:
                return {"status": "missed"}
            if b["high"] < lv["entry_stop"]:
                continue
            entry, stop = max(o, lv["entry_stop"]), lv["stop"]
            risk = entry - stop
            o = entry
        if b["low"] <= stop:
            return _result("stop", entry, min(stop, o), risk)
        if b["high"] >= lv["target"]:
            return _result("target", entry, max(lv["target"], o), risk)
        if b["high"] >= entry + risk:
            stop = max(stop, entry)
    return _result("time", entry, last, risk) if entry is not None else {"status": "no_trigger"}


def _result(status: str, entry: float, out: float, risk: float) -> dict:
    slip = SLIPPAGE_PCT / 100
    return {"status": status, "entry": round(entry, 4), "exit": round(out, 4), "r": round((out - entry) / risk, 3),
            "r_net": round((out * (1 - slip) - entry * (1 + slip)) / risk, 3)}


def returns(day: str, prices: dict, spy: dict) -> dict | None:
    """{"day0", "day1", "day5"}: the stock's % return from `day`'s open, less SPY's. prices, spy: {iso day: {"open",
    "close"}}. None when the stock has no bar that day. A stock that stopped trading (a buyout) keeps its last close."""
    if day not in prices:
        return None
    sessions = [d for d in sorted(spy) if d >= day]
    out = {}
    for name, n in HORIZONS.items():
        end = sessions[n]
        got = max(d for d in prices if day <= d <= end)
        out[name] = round(((prices[got]["close"] / prices[day]["open"]) - (spy[end]["close"] / spy[day]["open"])) * 100, 3)
        if got != end:
            out["last_price"] = got
    return out


def load(log: Path = LOG) -> list[dict]:
    """Every logged outcome, oldest first."""
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]


def run(since: str = "", now: datetime | None = None, daily=None, minutes=None, log: Path = LOG,
        root: Path | None = None) -> dict:
    """Log the outcome of every read since `since` whose day5 close is in and that isn't logged yet. now: ET.
    daily(symbol, first) -> {iso day: {"open", "close"}}; minutes(symbol, day) -> 1-minute bars (default: market's)."""
    from . import market

    daily, minutes = daily or market.daily_prices, minutes or market.day_bars
    now = now or datetime.now(ZoneInfo("America/New_York"))
    today = now.date().isoformat()
    done = {r["id"] for r in load(log)}
    todo = [r for r in reads.all_reads(root, since=since or None) if r["id"] not in done]
    if not todo:
        return {"logged": 0, "waiting": 0, "no_price": []}
    first = min(r["id"][:10] for r in todo)
    try:
        spy = {d: p for d, p in daily("SPY", date.fromisoformat(first)).items()
               if d < today or (d == today and now.strftime("%H:%M") >= SETTLED)}
    except Exception as e:  # feed down: a later run fills it in
        return {"logged": 0, "waiting": len(todo), "note": f"no SPY prices ({type(e).__name__}); try again later"}
    last = max(HORIZONS.values())
    ready = [r for r in todo if r["id"][:10] in spy and sum(d >= r["id"][:10] for d in spy) > last]
    cache: dict[str, dict] = {}
    new, no_price, waiting = [], [], len(todo) - len(ready)
    for r in ready:
        day, sym = r["id"][:10], r["ticker"]
        if sym not in cache:
            try:
                cache[sym] = daily(sym, date.fromisoformat(first))
            except Exception:
                cache[sym] = {}
        ret = returns(day, cache[sym], spy)
        if ret is None:
            no_price.append(r["id"])
            continue
        try:
            bars = minutes(sym, date.fromisoformat(day))
        except Exception:
            bars = []
        if not bars and (now.date() - date.fromisoformat(day)).days < MINUTE_BARS_DAYS:
            waiting += 1
            continue
        new.append({"id": r["id"], "date": day, "symbol": sym, "ret": ret, "breakout": breakout(bars)})
    if new:
        paths.ensure(log.parent)
        with log.open("a", encoding="utf-8") as f:
            f.writelines(json.dumps(r) + "\n" for r in new)
    return {"logged": len(new), "waiting": waiting, "no_price": no_price}


# ---- the comparison

def groups(read: dict) -> set[str]:
    """Every group a read falls in, by today's rules."""
    cat = read["catalyst_type"]
    m = read["materiality"]
    out = {f"materiality {'4-5' if m >= 4 else m}", f"gap {read['gap_fits_news']}",
           f"challenge {read['challenge']['verdict']}",
           "no news found" if cat == "none_found" else
           "catalyst the gate takes" if cat in gate.LONG_CATALYSTS else "other catalyst"}
    if gate.passes(read):
        out.add("passes the gate")
    if books.is_drift(read):
        out.add("passes the drift rule")
    if cat == "offering" or NEGATIVE_FLAGS & set(read["red_flags"]):
        out.add("dilution or going concern")
    return out


def difference(rows: list[tuple[str, bool, float]], runs: int = RUNS) -> dict | None:
    """The mean of the picked values less the mean of the rest, with a 95% interval from resampling whole days. rows:
    (day, picked, value). None when either side is empty."""
    days: dict[str, list[float]] = {}
    for day, picked, v in rows:
        d = days.setdefault(day, [0, 0.0, 0, 0.0])  # picked: count, sum; rest: count, sum
        d[0 if picked else 2] += 1
        d[1 if picked else 3] += v

    def diff(ds):
        a, x, b, y = (sum(c) for c in zip(*ds))
        return x / a - y / b if a and b else None

    real = diff(days.values()) if days else None
    if real is None:
        return None
    rng, pool = random.Random(SEED), list(days.values())
    draws = sorted(d for d in (diff(rng.choices(pool, k=len(pool))) for _ in range(runs)) if d is not None)
    return {"diff": round(real, 3),
            "ci95": [round(draws[int(0.025 * len(draws))], 3), round(draws[int(0.975 * len(draws))], 3)]}


def _verdict(n: int, top: int, days: int, diff: dict | None, net: float | None) -> str:
    if n < MIN_READS or top < MIN_TOP or days < MIN_DAYS or diff is None:
        return (f"too few: {n} of {MIN_READS} reads, {top} of {MIN_TOP} that pass the rule, {days} of {MIN_DAYS} days")
    lo, hi = diff["ci95"]
    if lo > 0:
        return "the reads add something" if net > 0 else "better than the other gappers, but not after costs"
    return "worse than the gappers it turned down" if hi < 0 else "no difference shown"


def _primary(joined: list[tuple], runs: int) -> dict:
    got = [(r["date"], "passes the drift rule" in gs, r["ret"][PRIMARY]) for r, _, gs in joined]
    top = [v for _, picked, v in got if picked]
    net = round(statistics.fmean(top) - 2 * COST_PCT, 3) if top else None
    diff = difference(got, runs)
    return {"verdict": _verdict(len(got), len(top), len({d for d, _, _ in got}), diff, net), "reads": len(got),
            "picked": len(top), "mean_vs_spy_after_costs_pct": net, "vs_rest": diff}


def _moves(pairs: list[tuple[float, float]]) -> dict:
    """Expected moves against the day's real ones, open to close less SPY's. actual_over_expected is the size of the
    real move, up or down, per 1% expected: about FAIR_RATIO when the expected move is right, less when it's too
    generous, more when it's too small. reached: how many went up at least as far as expected."""
    if not pairs:
        return {"reads": 0}
    want, got = statistics.fmean(e for e, _ in pairs), statistics.fmean(abs(a) for _, a in pairs)
    return {"reads": len(pairs), "mean_expected_pct": round(want, 2), "mean_actual_size_pct": round(got, 2),
            "actual_over_expected": round(got / want, 2) if want else None, "right_would_be": FAIR_RATIO,
            "reached": sum(a >= e for e, a in pairs)}


def summary(rows: list[dict], all_reads: list[dict], runs: int = RUNS) -> dict:
    """The primary question, every group against the rest at each horizon, the replayed breakout, and the expected moves
    against what happened."""
    by = {r["id"]: r for r in all_reads}
    joined = [(r, by[r["id"]], groups(by[r["id"]])) for r in rows if r["id"] in by]
    if not joined:
        return {"reads": 0, "note": "no outcomes logged yet: `fp outcomes`"}
    names = sorted({g for _, _, gs in joined for g in gs})
    days = len({r["date"] for r, _, _ in joined})

    def table(value, keep=lambda r: True, unit="mean_pct"):
        got = [(r["date"], gs, value(r)) for r, _, gs in joined if keep(r)]
        out = {"every gapper": {"n": len(got), unit: round(statistics.fmean(v for _, _, v in got), 3) if got else None}}
        for g in names:
            vs = [v for _, gs, v in got if g in gs]
            if vs:
                out[g] = {"n": len(vs), unit: round(statistics.fmean(vs), 3), "median": round(statistics.median(vs), 3),
                          "vs_rest": difference([(d, g in gs, v) for d, gs, v in got], runs) if len(vs) >= MIN_GROUP
                          else None}
        return out

    by_horizon = {h: table(lambda r, h=h: r["ret"][h]) for h in HORIZONS}
    filled = lambda r: "r_net" in r["breakout"]
    tries = {}
    for g in ("every gapper", "passes the gate", "passes the drift rule"):
        mine = [r for r, _, gs in joined if g == "every gapper" or g in gs]
        tries[g] = {"reads": len(mine), "filled": sum(filled(r) for r in mine),
                    "wins": sum(filled(r) and r["breakout"]["r_net"] > 0 for r in mine),
                    "total_r_net": round(sum(r["breakout"]["r_net"] for r in mine if filled(r)), 2)}
    guess = [(q["expected_move_pct"], r["ret"]["day0"]) for r, q, _ in joined
             if "expected_move" not in q and q.get("expected_move_pct") is not None]
    rule = [(moves.expected(q)["pct"], r["ret"]["day0"], gs) for r, q, gs in joined]
    rule = [m for m in rule if m[0]]  # none found, no ATR, or worth no move at all
    return {"reads": len(joined), "days": days,
            "primary": {"question": "over five sessions, do reads that pass the drift rule beat every other gapper?",
                        "every_read": _primary(joined, runs),
                        f"since_{CLEAN_SINCE}": _primary([j for j in joined if j[0]["date"] >= CLEAN_SINCE], runs)},
            "returns_less_spy": by_horizon, "breakout_replay": tries,
            "breakout_r": table(lambda r: r["breakout"]["r_net"], filled, "mean_r"),
            "expected_move": {"rule": _moves([m[:2] for m in rule]),
                              "rule, passes the gate": _moves([m[:2] for m in rule if "passes the gate" in m[2]]),
                              "claude's guess (until moves.py)": _moves(guess)}}
