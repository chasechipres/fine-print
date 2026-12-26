"""Fade tracking: do gaps bigger than their news fade after the open? Measurement only: nothing here places, plans
or sizes an order.

Each read scores gap_fits_news. The inplay-long gate trades only "under" and "fits", so an "over" read (the gap is
bigger than the news is worth) is skipped. Before any short-side strategy is built, `fp fades` checks whether those
gaps actually fade, with a mechanical same-day short on the day's 1-minute bars, the mirror of the long breakout in
gate.py and read from its constants:

    opening range  high/low of the first gate.ORB_MINUTES of the session (9:30-9:35 ET)
    entry          the first 1-minute close below the range low, from the range's end to gate.ENTRY_CUTOFF
                   (none by then: "no_trigger")
    stop, target   the range high; entry - gate.TARGET_R x (stop - entry)
    exit           the stop or the target, whichever a later bar touches first (a bar that touches both counts as the
                   stop: the conservative case), else the close of the bar that ends at gate.SAME_DAY_EXIT
    mae            the worst move against the short before the exit (the highest high, capped at the stop)

Every read of the day is simulated, so "fits" (and "under") are the control group for "over". Results go to
private/logs/fades.jsonl, one line per read, once: a read already logged isn't simulated again, and a day that
isn't over yet (or has no bars) isn't logged, so a later run fills it in. Bars come from Alpaca when its keys are
set (years of history, so a missed day can be filled in later with --since), else from Yahoo (about 30 days).
"""

import json
from datetime import date, datetime, timedelta
from pathlib import Path

from . import gate, paths, reads

LOG = paths.LOGS / "fades.jsonl"
OPEN = "09:30"  # ET
SLIPPAGE_PCT = 0.25  # a side, in avg_r_net (the same as the VWAP test)
DONE = ("target", "stop", "time", "no_trigger")  # finished results; "incomplete" and "no_data" are retried


def _hhmm(t: datetime) -> str:
    return t.strftime("%H:%M")


def _plus(hhmm: str, minutes: int) -> str:
    return (datetime.strptime(hhmm, "%H:%M") + timedelta(minutes=minutes)).strftime("%H:%M")


def simulate(bars: list[dict]) -> dict:
    """The same-day short on one session's 1-minute bars, in order: {"start": ET datetime, "high", "low", "close"}."""
    range_end = _plus(OPEN, gate.ORB_MINUTES)
    opening = [b for b in bars if OPEN <= _hhmm(b["start"]) < range_end]
    if not opening:
        return {"status": "no_data"}
    hi, lo = max(b["high"] for b in opening), min(b["low"] for b in opening)
    out: dict = {"range_high": round(hi, 4), "range_low": round(lo, 4)}
    latest = max(_hhmm(b["start"]) for b in bars)
    session = [b for b in bars if range_end <= _hhmm(b["start"]) < gate.SAME_DAY_EXIT]
    i = next((k for k, b in enumerate(session) if _hhmm(b["start"]) < gate.ENTRY_CUTOFF and b["close"] < lo), None)
    if i is None:
        closed = latest >= _plus(gate.ENTRY_CUTOFF, -1)  # the last entry bar (it closes at the cutoff) is in
        return {**out, "status": "no_trigger" if closed else "incomplete"}
    entry = session[i]["close"]
    risk = hi - entry
    target = entry - gate.TARGET_R * risk
    out.update(entry=round(entry, 4), entry_time=_hhmm(session[i]["start"]), stop=round(hi, 4),
               target=round(target, 4))
    worst, status, exit_px, exit_time = entry, None, None, None
    for b in session[i + 1:]:
        worst = max(worst, min(b["high"], hi))
        if b["high"] >= hi:
            status, exit_px = "stop", hi
        elif b["low"] <= target:
            status, exit_px = "target", target
        if status:
            exit_time = _hhmm(b["start"])
            break
    if status is None:
        if latest < _plus(gate.SAME_DAY_EXIT, -1):
            return {**out, "status": "incomplete"}
        status, exit_px, exit_time = "time", session[-1]["close"], _hhmm(session[-1]["start"])
    return {**out, "status": status, "exit": round(exit_px, 4), "exit_time": exit_time,
            "r": round((entry - exit_px) / risk, 2), "pct": round((entry - exit_px) / entry * 100, 2),
            "mae_r": round((worst - entry) / risk, 2), "mae_pct": round((worst - entry) / entry * 100, 2)}


def row(read: dict, result: dict) -> dict:
    """One log row: the read's fields that the summary groups by, and the simulated result."""
    return {"id": read["id"], "date": read["id"].partition("/")[0], "symbol": read["ticker"],
            "gap_fits_news": read["gap_fits_news"], "catalyst_type": read["catalyst_type"],
            "materiality": read["materiality"], "gap_pct": read.get("gap_pct"), **result}


def load(log: Path = LOG) -> list[dict]:
    """Every logged fade result, oldest first."""
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]


def run(since: str, until: str, fetch=None, log: Path = LOG, root: Path | None = None) -> dict:
    """Simulate every read dated since..until (YYYY-MM-DD, inclusive) not already logged, and log the finished
    ones. fetch(symbol, day) -> 1-minute bars (default: Yahoo)."""
    if fetch is None:
        from . import market

        fetch = market.day_bars
    logged = {r["id"]: r for r in load(log)}
    rows, new = [], []
    for read in reads.all_reads(root, since=since):
        day = read["id"].partition("/")[0]
        if day > until:
            continue
        if read["id"] in logged:
            rows.append({**logged[read["id"]], "already_logged": True})
            continue
        r = row(read, simulate(fetch(read["ticker"], date.fromisoformat(day))))
        rows.append(r)
        if r["status"] in DONE:
            new.append(r)
    if new:
        paths.ensure(log.parent)
        with log.open("a", encoding="utf-8") as f:
            f.writelines(json.dumps(r) + "\n" for r in new)
    return {"reads": len(rows), "logged": len(new), "summary": summary(rows), "rows": rows}


def r_net(r: dict) -> float:
    """A triggered row's R after SLIPPAGE_PCT on each fill. A short sale's borrow fee, and whether the shares could be
    borrowed at all, aren't known here, so the real result is worse."""
    slip = SLIPPAGE_PCT / 100
    return (r["entry"] * (1 - slip) - r["exit"] * (1 + slip)) / (r["stop"] - r["entry"])


def _stats(rows: list[dict]) -> dict:
    done = [r for r in rows if r["status"] in DONE]
    hit = [r for r in done if r["status"] != "no_trigger"]
    wins = sum(1 for r in hit if r["r"] > 0)

    def avg(key):
        return round(sum(r[key] for r in hit) / len(hit), 2) if hit else None

    return {"samples": len(done), "triggered": len(hit),
            "trigger_rate": round(len(hit) / len(done), 2) if done else None,
            "wins": wins, "win_rate": round(wins / len(hit), 2) if hit else None,
            "avg_r": avg("r"),
            "avg_r_net": round(sum(map(r_net, hit)) / len(hit), 2) if hit else None,
            "avg_pct": avg("pct"), "avg_mae_r": avg("mae_r")}


def summary(rows: list[dict]) -> dict:
    """Count, trigger rate, win rate and average R, before and after slippage (r_net): all reads, by gap_fits_news
    ("over" vs the control) and by catalyst. Only finished results count; a win is a short that closed above zero R."""
    def group(key):
        out: dict[str, list] = {}
        for r in rows:
            out.setdefault(str(r[key]), []).append(r)
        return {k: _stats(v) for k, v in sorted(out.items())}

    return {"all": _stats(rows), "by_gap_fits_news": group("gap_fits_news"), "by_catalyst": group("catalyst_type")}
