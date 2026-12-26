"""The watcher: a price loop with no model in it, run between exit checks so the session wakes only when needed.

`fp monitor` polls Yahoo quotes every minute during regular hours and exits as soon as something needs Claude,
printing one JSON line per event:

- STOP_HIT, TARGET_HIT, AT_1R: an open plan's level (a leveraged fund is tracked on its stock). A plan whose
  breakout entry hasn't filled yet fires too: a STOP_HIT then means the entry should be cancelled
- ENTRY_LEVEL: before 10:30 ET, an `[inplay]` plan's entry price (its breakout trigger) is reached, so the exit check
  can confirm the fill (live) or run `fp paper check` (paper) and place the protective stop
- SAME_DAY_EXIT: an `[inplay]` position (the tag anywhere among the thesis's leading tags) is still open at 15:45 ET

It also exits, with one final line, when there's nothing to watch (IDLE), at the end of its heartbeat
(HEARTBEAT, `--minutes`), at the close (CLOSED), or when quotes stop coming (FEED_DOWN): a watcher that has
stopped never looks like a quiet market. Run it in the background; its exit wakes the session, which confirms
on a Robinhood quote before acting. Yahoo can lag, so an event is a reason to look, never a trade by itself.

Each event fires once per level and day (private/state/monitor.json, local to this machine), so a target that's
been handled doesn't wake the session again; a raised stop is a new level and can fire.

Every run appends one line to private/logs/monitor.jsonl (local): when it watched, how it ended and which events
it raised, each with its time. `fp monitor --stats` sums it per day for the weekly review.
"""

import json
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from . import exits, gate, paths, record

ET = ZoneInfo("America/New_York")
FIRED = paths.STATE / "monitor.json"
LOG = paths.LOGS / "monitor.jsonl"
OPEN, SAME_DAY_EXIT_AT = "09:30", "15:45"  # ET
STALE_QUOTE_MIN = 10  # a quote older than this during regular hours counts as missing
FEED_DOWN_POLLS = 5  # consecutive polls with a symbol unpriced before the watcher gives up
PLAN_SIGNALS = ("STOP_HIT", "TARGET_HIT", "AT_1R")


def hhmm(t: datetime) -> str:
    """The time as HH:MM in US Eastern."""
    return t.astimezone(ET).strftime("%H:%M")


def market_open(now: datetime, close: str = "16:00") -> bool:
    """Whether `now` falls in the regular session on a weekday (holidays aren't known)."""
    et = now.astimezone(ET)
    return et.weekday() < 5 and OPEN <= hhmm(et) < close


def quoted_symbol(plan: dict) -> str:
    """The symbol whose price a plan's levels are on: the underlying for a leveraged fund."""
    return plan.get("underlying") or plan["symbol"]


def symbols(open_plans: list[dict]) -> list[str]:
    """Every symbol to quote for these plans."""
    return sorted({quoted_symbol(p) for p in open_plans})


def events(open_plans: list[dict], prices: dict[str, float], now: datetime) -> list[dict]:
    """Every event for this poll (before de-duplication)."""
    out = []
    for p in open_plans:
        px = prices.get(quoted_symbol(p))
        if px is not None:
            for sig in exits.evaluate(p, px, now.astimezone(ET).date()):
                if sig in PLAN_SIGNALS:
                    level = p["target"] if sig == "TARGET_HIT" else p["stop"]
                    out.append({"event": sig, "symbol": p["symbol"], "underlying": p.get("underlying"),
                                "level": level, "price": px})
        inplay = "inplay" in record.tags(p)
        if inplay and px is not None and p.get("price") is not None and hhmm(now) < gate.ENTRY_CUTOFF and (
                px >= p["price"] if p["direction"] == "bullish" else px <= p["price"]):
            out.append({"event": "ENTRY_LEVEL", "symbol": p["symbol"], "level": p["price"], "price": px})
        if inplay and hhmm(now) >= SAME_DAY_EXIT_AT:
            out.append({"event": "SAME_DAY_EXIT", "symbol": p["symbol"], "level": None, "price": px})
    return out


def key(e: dict, day: date) -> str:
    """A key that identifies one event on one day, so it fires only once."""
    return f"{day.isoformat()}|{e['symbol']}|{e['event']}|{e['level']}"


def load_fired(path: Path) -> set[str]:
    """The event keys that already fired."""
    return set(json.loads(path.read_text())) if path.exists() else set()


def save_fired(fired: set[str], day: date, path: Path) -> None:
    """Save the fired event keys, keeping only today's."""
    paths.ensure(path.parent)
    path.write_text(json.dumps(sorted(k for k in fired if k.startswith(day.isoformat()))))  # today's only


def yahoo_quotes(syms: list[str], now: datetime) -> dict[str, float]:
    """Last 1-minute close per symbol; a symbol with no bar in the last STALE_QUOTE_MIN minutes is left out."""
    import yfinance as yf

    from .market import yahoo_symbol

    out = {}
    for s in syms:
        try:
            h = yf.Ticker(yahoo_symbol(s)).history(period="1d", interval="1m")
            if len(h) and now - h.index[-1].to_pydatetime() <= timedelta(minutes=STALE_QUOTE_MIN):
                out[s] = round(float(h["Close"].iloc[-1]), 2)
        except Exception:
            pass
    return out


def run(minutes: float, interval: float = 60, close: str = "16:00", emit=print, now=lambda: datetime.now(ET),
        sleep=time.sleep, quotes=yahoo_quotes, fired_path: Path = FIRED, plans_path: Path = exits.PLANS,
        log_path: Path | None = None) -> str:
    """Poll until an event, the heartbeat, the close or a dead feed. Returns the final state it printed.
    log_path: append this run's summary there (the CLI passes LOG)."""
    start, misses, raised, detail = now(), {}, [], []

    def final(state: str, t: datetime, **extra) -> str:
        emit(json.dumps({"monitor": state, "time": hhmm(t)} | extra))
        if log_path is not None:
            paths.ensure(log_path.parent)
            with log_path.open("a") as f:
                f.write(json.dumps({"date": t.astimezone(ET).date().isoformat(), "start": hhmm(start),
                                    "end": hhmm(t), "state": state, "events": raised,
                                    **({"detail": detail} if detail else {})}) + "\n")
        return state

    while True:
        t = now()
        if not market_open(t, close):
            return final("CLOSED", t)
        ps = exits.open_plans(exits.load(plans_path))
        syms = symbols(ps)
        if not syms:
            return final("IDLE", t, note="no open plans")
        prices = quotes(syms, t)
        for s in syms:
            misses[s] = 0 if s in prices else misses.get(s, 0) + 1
        dead = sorted(s for s, n in misses.items() if n >= FEED_DOWN_POLLS)
        if dead:
            return final("FEED_DOWN", t, symbols=dead,
                         note="no fresh Yahoo quote for 5 polls; fall back to 15-minute exit checks")
        day, fired = t.astimezone(ET).date(), load_fired(fired_path)
        new = [e for e in events(ps, prices, t) if key(e, day) not in fired]
        if new:
            for e in new:
                emit(json.dumps(e | {"time": hhmm(t), "source": "Yahoo (confirm on Robinhood)"}))
            save_fired(fired | {key(e, day) for e in new}, day, fired_path)
            raised = [e["event"] for e in new]
            detail = [{"event": e["event"], "symbol": e["symbol"], "level": e["level"],
                       "at": t.astimezone(ET).isoformat(timespec="seconds")} for e in new]
            return final("EVENT", t, count=len(new))
        if (t - start).total_seconds() >= minutes * 60:
            return final("HEARTBEAT", t, watching=syms)
        sleep(interval)


def level_events(path: Path = LOG) -> list[dict]:
    """Every event raised, with its time: {"event", "symbol", "level", "at"} (`fp paper costs` times exits by it)."""
    lines = path.read_text().splitlines() if path.exists() else []
    return [e for line in lines for e in json.loads(line).get("detail", [])]


def stats(path: Path = LOG, since: str | None = None) -> list[dict]:
    """Per day: watcher runs (each one ends in a model wake-up), events by type, minutes watched, and the checks a
    15-minute loop would have run over those minutes."""
    days: dict[str, dict] = {}
    for line in (path.read_text().splitlines() if path.exists() else []):
        r = json.loads(line)
        if since and r["date"] < since:
            continue
        d = days.setdefault(r["date"], {"date": r["date"], "runs": 0, "minutes": 0, "events": {}, "ended": {}})
        d["runs"] += 1
        h1, m1 = map(int, r["start"].split(":"))
        h2, m2 = map(int, r["end"].split(":"))
        d["minutes"] += max(0, (h2 * 60 + m2) - (h1 * 60 + m1))
        d["ended"][r["state"]] = d["ended"].get(r["state"], 0) + 1
        for e in r["events"]:
            d["events"][e] = d["events"].get(e, 0) + 1
    for d in days.values():
        d["loop_15min_checks"] = -(-d["minutes"] // 15)  # ceiling
    return sorted(days.values(), key=lambda d: d["date"])
