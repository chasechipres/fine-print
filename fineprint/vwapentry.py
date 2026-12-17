"""The VWAP second entry: a measurement of a second way into a read that passed the gate but never broke out.
Nothing here places, plans or sizes an order; the 9:30 entry, the gate and the guardrails are unchanged.

When a read passes the gate, the 9:30 opening-range breakout rests until gate.ENTRY_CUTOFF and is then cancelled.
Some of those names dip, then recover later in the morning. `fp vwap` simulates, on the day's bars, whether
buying that recovery would have worked:

    breakout   the 9:30 entry's trigger (gate.orb's entry_stop, from the 9:30-9:35 range) traded by the cutoff:
               that read had its breakout, so it isn't a case ("breakout")
    vwap       the session's volume-weighted average price from 9:30, on 5-minute bars (typical price x volume)
    signal     the first 5-minute bar, starting 9:45 to 11:25 ET (so it closes by 11:30), that closes above the
               VWAP after an earlier 5-minute close below it; none: "no_signal"
    entry      the next 5-minute bar's open
    stop       the session's low so far, through the signal bar
    target     entry + gate.TARGET_R x (entry - stop), filled on a touch (at the bar's open if it opened above it)
    exit       the stop or the target, whichever a bar touches first (a bar that touches both counts as the
               stop: the conservative case; one that opens below the stop exits at its open), else the close of
               the bar that ends at gate.SAME_DAY_EXIT

5-minute bars are built from the day's 1-minute bars (market.day_bars: Alpaca, else Yahoo). Yahoo's bars carry no
open, so a 5-minute bar built from them opens at the previous bar's close. A result carries r and pct, and r_slip:
the same trade with SLIPPAGE_PCT off each fill.

Only reads that pass the gate are simulated. Results go to private/logs/vwap.jsonl, one line per read, once; a day
that isn't over yet (or has no bars) isn't logged, so a later run fills it in. `fp vwap --summary` reads the
running count and R.
"""

import json
from datetime import date, datetime, timedelta
from pathlib import Path

from . import gate, paths, reads

LOG = paths.LOGS / "vwap.jsonl"
OPEN = "09:30"  # ET
SIGNAL_FIRST, SIGNAL_LAST = "09:45", "11:25"  # 5-minute bar starts; the 11:25 bar closes at 11:30
SLIPPAGE_PCT = 0.25
DONE = ("target", "stop", "time", "breakout", "no_signal", "no_range")  # "incomplete" and "no_data" are retried


def _hhmm(t: datetime) -> str:
    return t.strftime("%H:%M")


def _plus(hhmm: str, minutes: int) -> str:
    return (datetime.strptime(hhmm, "%H:%M") + timedelta(minutes=minutes)).strftime("%H:%M")


def five_minute(bars: list[dict]) -> list[dict]:
    """1-minute bars ({"start": ET datetime, "high", "low", "close", "volume"[, "open"]}) as 5-minute bars of
    the regular session, keyed by their start "HH:MM"."""
    out: dict[str, dict] = {}
    prev_close = None
    for b in sorted(bars, key=lambda b: b["start"]):
        t = b["start"].replace(minute=b["start"].minute - b["start"].minute % 5)
        k = _hhmm(t)
        if not OPEN <= k < "16:00":
            continue
        o = b.get("open") if b.get("open") is not None else (prev_close if prev_close is not None else b["close"])
        if k not in out:
            out[k] = {"t": k, "open": o, "high": b["high"], "low": b["low"], "close": b["close"],
                      "volume": b.get("volume") or 0.0}
        else:
            x = out[k]
            x.update(high=max(x["high"], b["high"]), low=min(x["low"], b["low"]), close=b["close"],
                     volume=x["volume"] + (b.get("volume") or 0.0))
        prev_close = b["close"]
    return [out[k] for k in sorted(out)]


def simulate(bars: list[dict]) -> dict:
    """The second entry on one session's 1-minute bars, in order."""
    if not bars:
        return {"status": "no_data"}
    latest = max(_hhmm(b["start"]) for b in bars)
    range_end = _plus(OPEN, gate.ORB_MINUTES)
    opening = [b for b in bars if OPEN <= _hhmm(b["start"]) < range_end]
    if not opening:
        return {"status": "no_range" if latest >= range_end else "no_data"}
    hi, lo = max(b["high"] for b in opening), min(b["low"] for b in opening)
    trigger = gate.orb(hi, lo)["entry_stop"]
    out: dict = {"range_high": round(hi, 4), "range_low": round(lo, 4), "orb_trigger": trigger}
    broke = next((b for b in bars if range_end <= _hhmm(b["start"]) < gate.ENTRY_CUTOFF and b["high"] >= trigger),
                 None)
    if broke:
        return {**out, "status": "breakout", "breakout_time": _hhmm(broke["start"])}
    if latest < _plus(gate.ENTRY_CUTOFF, -1):
        return {**out, "status": "incomplete"}
    five = five_minute(bars)
    pv = vol = 0.0
    below, low = False, float("inf")
    signal = None
    for i, b in enumerate(five):
        pv += (b["high"] + b["low"] + b["close"]) / 3 * b["volume"]
        vol += b["volume"]
        vwap = pv / vol if vol else b["close"]
        low = min(low, b["low"])
        if b["t"] > SIGNAL_LAST:
            break
        if b["close"] < vwap:
            below = True
        elif below and b["close"] > vwap and b["t"] >= SIGNAL_FIRST:
            signal = (i, vwap, low)
            break
    if signal is None:
        return {**out, "status": "no_signal" if latest >= _plus(SIGNAL_LAST, 4) else "incomplete"}
    i, vwap, stop = signal
    if i + 1 >= len(five):
        return {**out, "status": "incomplete"}
    entry_bar = five[i + 1]
    entry = entry_bar["open"]
    out.update(signal_time=five[i]["t"], vwap=round(vwap, 4), entry=round(entry, 4), entry_time=entry_bar["t"],
               stop=round(stop, 4))
    if entry <= stop:
        return {**out, "status": "no_signal", "note": "opened at or below the day's low"}
    risk = entry - stop
    target = entry + gate.TARGET_R * risk
    out["target"] = round(target, 4)
    status = exit_px = exit_time = None
    for b in five[i + 1:]:
        if b["t"] >= gate.SAME_DAY_EXIT:
            break
        if b["low"] <= stop:
            status, exit_px = "stop", min(stop, b["open"])
        elif b["high"] >= target:
            status, exit_px = "target", max(target, b["open"])
        if status:
            exit_time = b["t"]
            break
    if status is None:
        if latest < _plus(gate.SAME_DAY_EXIT, -1):
            return {**out, "status": "incomplete"}
        held = [b for b in five[i + 1:] if b["t"] < gate.SAME_DAY_EXIT]
        status, exit_px, exit_time = "time", held[-1]["close"], held[-1]["t"]
    slip = SLIPPAGE_PCT / 100
    entry_eff, exit_eff = entry * (1 + slip), exit_px * (1 - slip)
    return {**out, "status": status, "exit": round(exit_px, 4), "exit_time": exit_time,
            "r": round((exit_px - entry) / risk, 2), "r_slip": round((exit_eff - entry_eff) / risk, 2),
            "pct": round((exit_px - entry) / entry * 100, 2)}


def row(read: dict, result: dict) -> dict:
    """One log row: the read's fields that the summary groups by, and the simulated result."""
    return {"id": read["id"], "date": read["id"].partition("/")[0], "symbol": read["ticker"],
            "catalyst_type": read["catalyst_type"], "materiality": read["materiality"],
            "materiality_after_challenge": gate.materiality(read), "gap_fits_news": read["gap_fits_news"],
            "gap_pct": read.get("gap_pct"), **result}


def load(log: Path = LOG) -> list[dict]:
    """Every logged VWAP-entry result, oldest first."""
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]


def run(since: str, until: str, fetch=None, log: Path = LOG, root: Path | None = None, verdict=gate.passes) -> dict:
    """Simulate every read dated since..until (YYYY-MM-DD, inclusive) that passes the gate and isn't logged yet,
    and log the finished ones. fetch(symbol, day) -> 1-minute bars (default: market.day_bars)."""
    if fetch is None:
        from . import market

        fetch = market.day_bars
    logged = {r["id"]: r for r in load(log)}
    rows, new = [], []
    for read in reads.all_reads(root, since=since):
        day = read["id"].partition("/")[0]
        if day > until or not verdict(read):
            continue
        if read["id"] in logged:
            rows.append({**logged[read["id"]], "already_logged": True})
            continue
        try:
            bars = fetch(read["ticker"], date.fromisoformat(day))
        except Exception as e:  # feed down: retried next run
            rows.append(row(read, {"status": "no_data", "error": f"{type(e).__name__}: {e}"}))
            continue
        r = row(read, simulate(bars))
        rows.append(r)
        if r["status"] in DONE:
            new.append(r)
    if new:
        paths.ensure(log.parent)
        with log.open("a", encoding="utf-8") as f:
            f.writelines(json.dumps(r) + "\n" for r in new)
    return {"passing_reads": len(rows), "logged": len(new), "summary": summary(rows), "rows": rows}


def summary(rows: list[dict]) -> dict:
    """The running count: passing reads, how many broke out at 9:30 (not cases), the cases, how many signalled,
    wins and R (raw and with slippage). Only finished results count."""
    done = [r for r in rows if r.get("status") in DONE]
    cases = [r for r in done if r["status"] != "breakout"]
    traded = [r for r in cases if "r" in r]
    wins = sum(1 for r in traded if r["r_slip"] > 0)

    def total(key):
        return round(sum(r[key] for r in traded), 2)

    return {"passing_reads": len(done), "breakouts_at_930": len(done) - len(cases), "cases": len(cases),
            "entries": len(traded), "wins": wins, "win_rate": round(wins / len(traded), 2) if traded else None,
            "total_r": total("r"), "total_r_slip": total("r_slip"),
            "avg_r_slip": round(total("r_slip") / len(traded), 2) if traded else None,
            "trades": [{k: r.get(k) for k in ("id", "entry_time", "status", "exit_time", "r_slip")} for r in traded]}
