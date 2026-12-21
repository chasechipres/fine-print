"""Shadow trades: five simulated buys at the open every trading day, so the record grows even on days the breakout
never fires. Measurement only: nothing here places, plans or sizes a real or paper order; the gate, the 9:30
breakout, the option pick and the guardrails are unchanged.

The real entry waits for the stock to trade through its opening-range trigger by gate.ENTRY_CUTOFF, so a read can
pass every check and still never trade (MLYS on 2026-12-21). `fp shadow` takes each day's reads, ranks them the way
the pre-market cycle ranks its shortlist, and buys the top PICKS of them at the open, whatever the gate said:

    rank      reads that pass the gate first, then materiality (high first), gap_fits_news (under, fits, over),
              confidence (high first), ticker. A day with fewer than PICKS reads takes every read it has and says
              how many it was short; no picks are made up
    entry     the session's first 1-minute bar's open at 9:30 ET (Yahoo's bars carry no open: that bar's close)
    risk      the opening range's width: high - low of the first gate.ORB_MINUTES, the same risk a real breakout
              trade takes (entry at the range high, stop at its low)
    stop      entry - risk. It sits at or below the range's low, so it can't be hit before the range is complete
    target    entry + gate.TARGET_R x risk, filled on a touch (at the bar's open if it opened above it)
    exit      the stop or the target, whichever a 1-minute bar from 9:35 touches first (a bar that touches both
              counts as the stop: the conservative case; one that opens below the stop exits at its open), else the
              close of the last bar before gate.SAME_DAY_EXIT

Each pick is tagged so the record can be split: passed (the read passed the gate), rejected_by (the gate checks it
failed, the challenge among them, plus "option" when the options log shows the real cycle got as far as `fp opt
pick` and it chose none, a liquidity skip included), and breakout (whether the real 9:30 trigger traded by the
cutoff). The result is in stock R, like the other shadow tests: the bot's data sources keep past stock bars, not
past option chains, so the option a real trade would have bought can't be priced after the fact. r_slip takes
ENTRY_SLIPPAGE_PCT off the entry (the open's quotes are wide) and EXIT_SLIPPAGE_PCT off the exit.

Results go to private/logs/shadow.jsonl, one line per pick, once; a day that isn't over yet (or has no bars) isn't
logged, so a later run fills it in. Bars come from market.day_bars (Alpaca, years of history, else Yahoo, about
30 days), so a run with --since can fill in past days. `fp shadow --summary` and `fp quant` read the log.
"""

import json
import math
import statistics
from datetime import date, datetime, timedelta
from pathlib import Path

from . import gate, paths, reads

LOG = paths.LOGS / "shadow.jsonl"
PICKS = 5
OPEN = "09:30"  # ET
ENTRY_SLIPPAGE_PCT = 0.5
EXIT_SLIPPAGE_PCT = 0.25
FITS_ORDER = {"under": 0, "fits": 1, "over": 2}
DONE = ("target", "stop", "time", "no_range")  # "incomplete" and "no_data" are retried


def _hhmm(t: datetime) -> str:
    return t.strftime("%H:%M")


def _plus(hhmm: str, minutes: int) -> str:
    return (datetime.strptime(hhmm, "%H:%M") + timedelta(minutes=minutes)).strftime("%H:%M")


def rank(day_reads: list[dict], verdict=gate.passes) -> list[dict]:
    """One day's reads in pick order: gate passers first, then materiality, gap_fits_news, confidence, ticker."""
    def key(r):
        return (not verdict(r), -(r.get("materiality") or 0), FITS_ORDER.get(r.get("gap_fits_news"), 3),
                -(r.get("confidence") or 0), r.get("ticker", ""))
    return sorted(day_reads, key=key)


def rejected_by(read: dict, option_rows: list[dict] = ()) -> list[str]:
    """Why the real trade wouldn't have been taken: each gate check the read fails, plus "option" when the real
    cycle picked no option for it (the options log's choice none, liquidity skips included)."""
    out = [c["check"] for c in gate.evaluate(read) if not c["ok"]]
    if any(o.get("id") == read["id"] and o.get("choice") == "none" for o in option_rows):
        out.append("option")
    return out


def simulate(bars: list[dict]) -> dict:
    """A buy at the open on one session's 1-minute bars ({"start": ET datetime, "high", "low", "close"[, "open"]})."""
    if not bars:
        return {"status": "no_data"}
    bars = sorted(bars, key=lambda b: b["start"])
    latest = max(_hhmm(b["start"]) for b in bars)
    range_end = _plus(OPEN, gate.ORB_MINUTES)
    opening = [b for b in bars if OPEN <= _hhmm(b["start"]) < range_end]
    if not opening:
        return {"status": "no_range" if latest >= range_end else "no_data"}
    if latest < _plus(range_end, -1):
        return {"status": "incomplete"}
    first = opening[0]
    entry = first["open"] if first.get("open") is not None else first["close"]
    hi, lo = max(b["high"] for b in opening), min(b["low"] for b in opening)
    out: dict = {"entry": round(entry, 4), "entry_time": _hhmm(first["start"]), "range_high": round(hi, 4),
                 "range_low": round(lo, 4)}
    risk = hi - lo
    if risk <= 0:
        return {**out, "status": "no_range", "note": "the opening range had no width"}
    stop, target = entry - risk, entry + gate.TARGET_R * risk
    trigger = gate.orb(hi, lo)["entry_stop"]
    out.update(stop=round(stop, 4), target=round(target, 4), orb_trigger=trigger,
               breakout=any(range_end <= _hhmm(b["start"]) < gate.ENTRY_CUTOFF and b["high"] >= trigger
                            for b in bars))
    held = [b for b in bars if range_end <= _hhmm(b["start"]) < gate.SAME_DAY_EXIT]
    status = exit_px = exit_time = None
    for b in held:
        o = b.get("open")
        if b["low"] <= stop:
            status, exit_px = "stop", min(stop, o) if o is not None else stop
        elif b["high"] >= target:
            status, exit_px = "target", max(target, o) if o is not None else target
        if status:
            exit_time = _hhmm(b["start"])
            break
    if status is None:
        if not held or latest < _plus(gate.SAME_DAY_EXIT, -1):
            return {**out, "status": "incomplete"}
        status, exit_px, exit_time = "time", held[-1]["close"], _hhmm(held[-1]["start"])
    entry_eff = entry * (1 + ENTRY_SLIPPAGE_PCT / 100)
    exit_eff = exit_px * (1 - EXIT_SLIPPAGE_PCT / 100)
    return {**out, "status": status, "exit": round(exit_px, 4), "exit_time": exit_time,
            "r": round((exit_px - entry) / risk, 2), "r_slip": round((exit_eff - entry_eff) / risk, 2),
            "pct": round((exit_px - entry) / entry * 100, 2)}


def row(read: dict, pick: int, passed: bool, why: list[str], result: dict) -> dict:
    """One log row: the pick's rank and tags, the read's fields the summary groups by, and the result."""
    return {"id": read["id"], "date": read["id"].partition("/")[0], "symbol": read["ticker"], "pick": pick,
            "passed": passed, "rejected_by": why, "catalyst_type": read["catalyst_type"],
            "materiality": read["materiality"], "gap_fits_news": read["gap_fits_news"],
            "challenge": (read.get("challenge") or {}).get("verdict"), "gap_pct": read.get("gap_pct"), **result}


def load(log: Path = LOG) -> list[dict]:
    """Every logged shadow trade, oldest first."""
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]


def run(since: str, until: str, fetch=None, log: Path = LOG, root: Path | None = None, verdict=gate.passes,
        option_rows: list[dict] | None = None, picks: int = PICKS) -> dict:
    """Simulate the top `picks` reads of every day since..until (YYYY-MM-DD, inclusive) that aren't logged yet, and
    log the finished ones. fetch(symbol, day) -> 1-minute bars (default: market.day_bars); option_rows: the options
    log (default: options.load())."""
    if fetch is None:
        from . import market

        fetch = market.day_bars
    if option_rows is None:
        from . import options

        option_rows = options.load()
    logged = {r["id"]: r for r in load(log)}
    by_day: dict[str, list[dict]] = {}
    for read in reads.all_reads(root, since=since):
        day = read["id"].partition("/")[0]
        if day <= until:
            by_day.setdefault(day, []).append(read)
    rows, new, days = [], [], []
    for day in sorted(by_day):
        chosen = rank(by_day[day], verdict)[:picks]
        days.append({"date": day, "reads": len(by_day[day]), "picks": len(chosen), "short": picks - len(chosen)})
        for i, read in enumerate(chosen, 1):
            if read["id"] in logged:
                rows.append({**logged[read["id"]], "already_logged": True})
                continue
            passed = bool(verdict(read))
            why = rejected_by(read, option_rows)
            try:
                bars = fetch(read["ticker"], date.fromisoformat(day))
            except Exception as e:  # feed down: retried next run
                rows.append(row(read, i, passed, why, {"status": "no_data", "error": f"{type(e).__name__}: {e}"}))
                continue
            r = row(read, i, passed, why, simulate(bars))
            rows.append(r)
            if r["status"] in DONE:
                new.append(r)
    if new:
        paths.ensure(log.parent)
        with log.open("a", encoding="utf-8") as f:
            f.writelines(json.dumps(r) + "\n" for r in new)
    return {"days": days, "logged": len(new), "summary": summary(rows), "rows": rows}


def stats(rs: list[float]) -> dict:
    """Trades, wins, win rate, total and mean R (after slippage) and the t-stat of the mean."""
    n = len(rs)
    mean = sum(rs) / n if n else None
    sd = statistics.stdev(rs) if n > 1 else 0.0
    wins = sum(1 for r in rs if r > 0)
    return {"trades": n, "wins": wins, "win_rate": round(wins / n, 3) if n else None,
            "total_r": round(sum(rs), 2), "mean_r": round(mean, 3) if mean is not None else None,
            "t_stat": round(mean / (sd / math.sqrt(n)), 2) if n > 1 and sd > 0 else None}


def summary(rows: list[dict]) -> dict:
    """The running record, in R after slippage: every finished shadow trade, then split by whether the read passed
    the gate, by the gate check (or "option") that rejected it, by whether the real breakout fired, and by pick."""
    traded = [r for r in rows if r.get("status") in DONE and "r_slip" in r]

    def by(key):
        groups: dict[str, list[float]] = {}
        for r in traded:
            for k in key(r):
                groups.setdefault(k, []).append(r["r_slip"])
        return {k: stats(v) for k, v in sorted(groups.items())}

    return {"days": len({r["date"] for r in traded}), "all": stats([r["r_slip"] for r in traded]),
            "raw_total_r": round(sum(r["r"] for r in traded), 2),
            "by_gate": by(lambda r: ["passed" if r["passed"] else "rejected"]),
            "by_rejection": by(lambda r: r["rejected_by"] or ["none"]),
            "by_breakout": by(lambda r: ["breakout" if r.get("breakout") else "no breakout"]),
            "by_pick": by(lambda r: [str(r["pick"])])}
