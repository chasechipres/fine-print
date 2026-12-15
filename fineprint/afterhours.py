"""The after-hours entry test: a paper-only side-by-side with the 9:30 opening-range entry. Nothing here places,
plans or sizes a real or paper order; every entry is simulated from 5-minute bars, so the hook's trading window
(regular session only) stays as it is.

When news comes out after the close (earnings at 16:05, say), the evening cycle reads it that evening and saves
the read under the next trading day. If the read passes the gate, `fp ah add` logs it as a candidate before the
entry window, with the time the news came out. The entry is then mechanical, read later from bars by `fp ah run`:

    range     high/low of the 30 minutes (six 5-minute bars) from the first bar that starts at or after the news
              came out (never before the 16:00 close), so the closing-auction print and pre-news trading stay out
              of it; news at 16:07 makes the range 16:10-16:40
    entry     the close of the first 5-minute bar, from the bar after the range to the 19:55 bar, that closes above
              the range high (and closes after the candidate was logged: no hindsight); none by then, or a range
              that can't finish by 19:55: "no_trigger"
    size      sizing.shares at SHARE_RISK_PCT of the account logged with the candidate, capped by its order limit
    stop      the range low. Outside the regular session (after-hours, overnight, pre-market) it's hit only by a
              5-minute close at or below it, and exits at that close; from 9:30 ET any touch counts, and a bar that
              opens below the stop exits at its open
    target    entry + gate.TARGET_R x (entry - stop), filled on a touch (at the bar's open if it opened above it)
    exit      the stop or the target, whichever comes first (a regular-session bar that touches both counts as the
              stop), else the close of the read day's last bar before gate.SAME_DAY_EXIT

Times are bar starts in ET. A result also carries r_slip and pnl_slip: the same trade with SLIPPAGE_PCT taken off
each fill outside the regular session, since after-hours quotes are thin. Candidates and finished results go to
private/logs/afterhours.jsonl ("kind": "candidate" / "result"), each once; a trade still running (or a day with
no bars yet) isn't logged, so a later run fills it in. The weekly review compares them with the 9:30 trades that
cite the same reads (`fp ah summary`).
"""

import json
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from . import gate, paths, reads, sizing

LOG = paths.LOGS / "afterhours.jsonl"
ET = ZoneInfo("America/New_York")
CLOSE = "16:00"                 # the regular close the news has to come after
RANGE = timedelta(minutes=30)   # six 5-minute bars from the first bar that starts at or after the news
ENTRY_LAST = "19:55"            # a bar start; the 19:55 bar closes at 20:00, the end of after-hours
SESSION_OPEN, SESSION_CLOSE = "09:30", "16:00"
BAR = timedelta(minutes=5)
SLIPPAGE_PCT = 0.5
DONE = ("target", "stop", "time", "no_trigger", "no_range", "size_0")  # "incomplete" and "no_data" are retried


def _hm(t: datetime) -> str:
    return t.strftime("%H:%M")


def _at(day: date, hhmm: str) -> datetime:
    h, m = map(int, hhmm.split(":"))
    return datetime(day.year, day.month, day.day, h, m, tzinfo=ET)


def _regular(t: datetime) -> bool:
    return t.weekday() < 5 and SESSION_OPEN <= _hm(t) < SESSION_CLOSE


def _label(t: datetime) -> str:
    return t.strftime("%Y-%m-%d %H:%M")


def range_start(report_day: date, news_at: datetime | None) -> datetime:
    """The start of the first 5-minute bar that starts at or after the news (the close, without a news time)."""
    close = _at(report_day, CLOSE)
    t = max(news_at.astimezone(ET), close) if news_at else close
    steps = -((close - t) // BAR)  # bars from the close, rounded up
    return close + steps * BAR


def simulate(bars: list[dict], report_day: date, read_day: date, account: float, max_cost: float | None = None,
             added: datetime | None = None, news_at: datetime | None = None) -> dict:
    """The after-hours entry on 5-minute bars ({"start": ET datetime, "open", "high", "low", "close"}) from the
    news (or the report day's close) through the read day."""
    start = range_start(report_day, news_at)
    first, last = start + RANGE, _at(report_day, ENTRY_LAST)
    out: dict = {"range_start": _hm(start)}
    if first > last:
        return {**out, "status": "no_trigger"}  # the range can't finish in time for an entry bar
    bars = sorted((b for b in bars if b["start"] >= start), key=lambda b: b["start"])
    end = bars[-1]["start"] + BAR if bars else None

    def reached(t: datetime) -> bool:
        return end is not None and end >= t

    rng = [b for b in bars if start <= b["start"] < first]
    if not rng:
        return {**out, "status": "no_range" if reached(first) else "incomplete"}
    hi, lo = max(b["high"] for b in rng), min(b["low"] for b in rng)
    out.update(range_high=round(hi, 4), range_low=round(lo, 4))
    window = [b for b in bars if first <= b["start"] <= last and (added is None or b["start"] + BAR > added)]
    i = next((k for k, b in enumerate(bars) if b in window and b["close"] > hi), None)
    if i is None:
        return {**out, "status": "no_trigger" if reached(last + BAR) else "incomplete"}
    entry, stop = bars[i]["close"], lo
    risk = entry - stop
    target = entry + gate.TARGET_R * risk
    size = sizing.shares(account, entry, stop, sizing.SHARE_RISK_PCT, max_cost=max_cost)
    out.update(entry=round(entry, 4), entry_time=_label(bars[i]["start"]), stop=round(stop, 4),
               target=round(target, 4), shares=size["shares"])
    if size.get("capped_by"):
        out["capped_by"] = size["capped_by"]
    if size["shares"] < 1:
        return {**out, "status": "size_0"}
    cutoff = _at(read_day, gate.SAME_DAY_EXIT)
    status = exit_px = exit_bar = None
    for b in bars[i + 1:]:
        if b["start"] >= cutoff:
            break
        if _regular(b["start"]):
            if b["low"] <= stop:
                status, exit_px = "stop", min(stop, b["open"])
            elif b["high"] >= target:
                status, exit_px = "target", max(target, b["open"])
        elif b["close"] <= stop:
            status, exit_px = "stop", b["close"]
        elif b["high"] >= target:
            status, exit_px = "target", max(target, b["open"])
        if status:
            exit_bar = b
            break
    if status is None:
        if not reached(cutoff):
            return {**out, "status": "incomplete"}
        held = [b for b in bars[i + 1:] if b["start"] < cutoff]
        exit_bar = held[-1] if held else bars[i]
        status, exit_px = "time", exit_bar["close"]
    entry_eff = entry if _regular(bars[i]["start"]) else entry * (1 + SLIPPAGE_PCT / 100)
    exit_eff = exit_px if _regular(exit_bar["start"]) else exit_px * (1 - SLIPPAGE_PCT / 100)
    n = size["shares"]
    return {**out, "status": status, "exit": round(exit_px, 4), "exit_time": _label(exit_bar["start"]),
            "exit_session": "regular" if _regular(exit_bar["start"]) else "extended",
            "r": round((exit_px - entry) / risk, 2), "pnl": round(n * (exit_px - entry), 2),
            "r_slip": round((exit_eff - entry_eff) / risk, 2), "pnl_slip": round(n * (exit_eff - entry_eff), 2)}


def load(log: Path = LOG) -> list[dict]:
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]


def _append(rows: list[dict], log: Path) -> None:
    paths.ensure(log.parent)
    with log.open("a", encoding="utf-8") as f:
        f.writelines(json.dumps(r) + "\n" for r in rows)


def add(read: dict, news_at: datetime, account: float, max_cost: float | None, now: datetime | None = None,
        log: Path = LOG, verdict=gate.passes) -> dict:
    """Log a read as an after-hours candidate, before the entry window closes. Refused unless the read passes the
    gate, its news came out after the report day's close, it's saved under a later day (the next trading day),
    and it isn't logged already."""
    news_at = news_at if news_at.tzinfo else news_at.replace(tzinfo=ET)
    news_at = news_at.astimezone(ET)
    now = (now or datetime.now(ET)).astimezone(ET)
    report_day = news_at.date()
    read_day = date.fromisoformat(read["id"].partition("/")[0])
    if not verdict(read):
        raise ValueError(f"{read['id']} fails the gate (`fp gate {read['ticker']} --date {read_day}`): no entry")
    if _hm(news_at) < CLOSE:
        raise ValueError(f"the news came out at {_hm(news_at)} ET, before the {CLOSE} close: the after-hours entry "
                         "is only for news after the close")
    if not 0 < (read_day - report_day).days <= 4:
        raise ValueError(f"the read is for {read_day}, but the news came out {report_day}: save the evening read "
                         "under the next trading day (`fp read add --date`)")
    if now.date() != report_day or _hm(now) >= _hm(_at(report_day, ENTRY_LAST) + BAR):
        raise ValueError(f"it's {now:%Y-%m-%d %H:%M} ET: an after-hours candidate is logged on the report day "
                         f"({report_day}) before {ENTRY_LAST} ET")
    if any(r["id"] == read["id"] for r in load(log) if r.get("kind") == "candidate"):
        raise ValueError(f"{read['id']} is already an after-hours candidate")
    rec = {"kind": "candidate", "id": read["id"], "symbol": read["ticker"], "report_day": report_day.isoformat(),
           "read_day": read_day.isoformat(), "news_at": news_at.isoformat(timespec="minutes"),
           "added": now.isoformat(timespec="seconds"), "account": account, "max_cost": max_cost,
           "read_revision": read.get("revision", 0), "catalyst_type": read["catalyst_type"],
           "materiality": read["materiality"], "materiality_after_challenge": gate.materiality(read),
           "earnings_path": gate.earnings_path(read), "gap_pct": read.get("gap_pct"),
           "gap_fits_news": read["gap_fits_news"]}
    _append([rec], log)
    return rec


def _fetch(symbol: str, report_day: date, read_day: date) -> list[dict]:
    from datetime import time

    from . import market

    return market.alpaca_bars(symbol, report_day, read_day, time(16, 0))


def rows(log: Path = LOG) -> list[dict]:
    """Every candidate with its logged result, if it has one."""
    logged = load(log)
    done = {r["id"]: r for r in logged if r.get("kind") == "result"}
    out = []
    for c in (r for r in logged if r.get("kind") == "candidate"):
        res = {k: v for k, v in done.get(c["id"], {"status": "pending"}).items() if k not in ("kind", "id")}
        out.append({**{k: v for k, v in c.items() if k != "kind"}, **res})
    return out


def run(fetch=None, log: Path = LOG) -> dict:
    """Simulate every candidate without a logged result, and log the finished ones."""
    fetch = fetch or _fetch
    done = {r["id"] for r in load(log) if r.get("kind") == "result"}
    new, out = [], []
    for c in (r for r in load(log) if r.get("kind") == "candidate"):
        if c["id"] in done:
            continue
        report_day, read_day = date.fromisoformat(c["report_day"]), date.fromisoformat(c["read_day"])
        try:
            bars = fetch(c["symbol"], report_day, read_day)
        except Exception as e:  # keys missing, feed down: retried next run
            out.append({"id": c["id"], "status": "no_data", "error": f"{type(e).__name__}: {e}"})
            continue
        res = simulate(bars, report_day, read_day, c["account"], c.get("max_cost"),
                       datetime.fromisoformat(c["added"]), datetime.fromisoformat(c["news_at"]))
        out.append({"id": c["id"], **res})
        if res["status"] in DONE:
            new.append({"kind": "result", "id": c["id"], **res})
    if new:
        _append(new, log)
    return {"simulated": len(out), "logged": len(new), "rows": out}


def summary(rows: list[dict], journal: list[dict]) -> dict:
    """The after-hours entries next to the 9:30 trades that cite the same reads (from the journal's exits)."""
    orb = reads.trade_pnl(journal)
    finished = [r for r in rows if r.get("status") in DONE]
    traded = [r for r in finished if "r" in r]
    wins = sum(1 for r in traded if r["r"] > 0)

    def total(key):
        return round(sum(r[key] for r in traded), 2)

    pairs = []
    for r in rows:
        p = orb.get(r["id"])
        pairs.append({"id": r["id"], "afterhours": {k: r.get(k) for k in ("status", "entry_time", "exit_time", "r",
                                                                        "pnl", "pnl_slip")},
                      "orb_930": {"traded": p is not None, "pnl": round(sum(p), 2) if p else None}})
    orb_pnl = [sum(orb[r["id"]]) for r in rows if r["id"] in orb]
    return {"afterhours": {"candidates": len(rows), "finished": len(finished), "triggered": len(traded),
                           "wins": wins, "win_rate": round(wins / len(traded), 2) if traded else None,
                           "total_r": total("r"), "avg_r": round(total("r") / len(traded), 2) if traded else None,
                           "pnl": total("pnl"), "total_r_slip": total("r_slip"), "pnl_slip": total("pnl_slip")},
            "orb_930_same_reads": {"traded": len(orb_pnl), "wins": sum(1 for x in orb_pnl if x > 0),
                                   "pnl": round(sum(orb_pnl), 2)},
            "reads": pairs}
