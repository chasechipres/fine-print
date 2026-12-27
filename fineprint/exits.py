"""Exit plans (private/state/plans.json): how long each position is held, its safety stop, and what to do about an earnings
report. A plan is written before the buy and closed after the sale; nothing opens without one. It sells after a set
number of sessions (the reviewer can add more), before a report unless it says to hold through it, or at the stop, which only
moves up.
"""

import json
from datetime import date, datetime
from pathlib import Path

from . import paths, sessions

PLANS = paths.STATE / "plans.json"


def load(path: Path = PLANS) -> list[dict]:
    """Every exit plan, open and closed, from the plans file (an empty list when there is none yet)."""
    return json.loads(path.read_text()) if path.exists() else []


def save(plans: list[dict], path: Path = PLANS) -> None:
    """Write the whole plan list back to the plans file."""
    paths.ensure(path.parent)
    path.write_text(json.dumps(plans, indent=2))


def open_plans(plans: list[dict]) -> list[dict]:
    """The plans still open."""
    return [p for p in plans if p["status"] == "open"]


def has_entry_plan(symbol: str, path: Path = PLANS) -> bool:
    """Whether `symbol` has an open plan: nothing is bought without one."""
    return any(p["symbol"] == symbol.upper() for p in open_plans(load(path)))


def add_hold(symbol: str, price: float, stop: float, hold: int, earnings: str, thesis: str,
             path: Path = PLANS, read: str | None = None, report: date | None = None) -> dict:
    """A plan to hold shares for `hold` sessions. earnings: "sell_before" the next report, or "hold_through" it.
    read: the read behind it. report: its next report, for days when that can't be looked up."""
    symbol = symbol.upper()
    if not 0 < stop < price:
        raise ValueError(f"the stop {stop} must be below the price {price}")
    if hold < 1 or earnings not in ("sell_before", "hold_through"):
        raise ValueError("a hold plan needs 1 or more sessions, and earnings sell_before or hold_through")
    plans = load(path)
    if any(p["symbol"] == symbol for p in open_plans(plans)):
        raise ValueError(f"{symbol} already has an open plan; close it first")
    plan = {"symbol": symbol, "stop": round(stop, 4), "hold": hold, "earnings": earnings, "price": price,
            "thesis": thesis, "status": "open", "opened": datetime.now().isoformat(timespec="seconds"),
            "read": read, "report": report and report.isoformat()}
    plans.append(plan)
    save(plans, path)
    return plan


def split(symbol: str, ratio: float, day: str, path: Path = PLANS) -> dict:
    """Carry an open hold plan through a stock split on `day` (2.0 for a 2-for-1), once."""
    plans = load(path)
    plan = next(p for p in open_plans(plans) if p["symbol"] == symbol.upper())
    plan.update(stop=round(plan["stop"] / ratio, 4), price=round(plan["price"] / ratio, 4),
                splits=[*plan.get("splits", []), day])
    for k in ("stop_before", "initial_stop"):
        if plan.get(k):
            plan[k] = round(plan[k] / ratio, 4)
    if plan.get("stops"):
        plan["stops"] = [[d, round(level / ratio, 4)] for d, level in plan["stops"]]
    save(plans, path)
    return plan


def update(symbol: str, path: Path = PLANS, **fields) -> dict:
    """Change fields of an open plan: a longer hold, what to do about the next report, its date."""
    plans = load(path)
    plan = next(p for p in open_plans(plans) if p["symbol"] == symbol.upper())
    plan.update(fields)
    save(plans, path)
    return plan


def close(symbol: str, reason: str, path: Path = PLANS) -> dict:
    """Mark `symbol`'s open plan closed with `reason` and return it; raises ValueError when it has none."""
    plans = load(path)
    for p in open_plans(plans):
        if p["symbol"] == symbol.upper():
            p.update(status="closed", closed=datetime.now().isoformat(timespec="seconds"), close_reason=reason)
            save(plans, path)
            return p
    raise ValueError(f"no open plan for {symbol.upper()}")


def raise_stop(symbol: str, stop: float, path: Path = PLANS, since: str | None = None) -> dict:
    """Raise an open plan's stop. Never lowers it. since: the first day (YYYY-MM-DD) whose prices count against the new
    level. `stops` keeps every level with its first day, for `stop_on`. (`stop_since` and `stop_before` hold only the last
    raise. Nothing here reads them once `stops` is there: they're for a version of the bot from before it.)"""
    plans = load(path)
    for p in open_plans(plans):
        if p["symbol"] == symbol.upper():
            if stop <= p["stop"]:
                raise ValueError(f"new stop {stop} isn't above the current {p['stop']}; stops only move up")
            p["stops"] = [*_stops(p), [since or "", stop]]
            p.setdefault("initial_stop", p["stop"])
            if since:
                p.update(stop_since=since, stop_before=p["stop"])
            p["stop"] = stop
            save(plans, path)
            return p
    raise ValueError(f"no open plan for {symbol.upper()}")


def _stops(plan: dict) -> list[list]:
    """[[first day, level], ...], oldest first; the first one counts from the start ("")."""
    if plan.get("stops"):
        return plan["stops"]
    if plan.get("stop_since"):  # raised before `stops` was kept: what came in between isn't known, so it isn't guessed
        return [["", plan["initial_stop"]], [plan["stop_since"], plan["stop"]]]
    return [["", plan["stop"]]]


def stop_on(plan: dict, day: str) -> float:
    """The stop that was in force on `day` (YYYY-MM-DD). A day's prices only ever count against its own stop: a stock that
    climbed since would otherwise be sold for an early price that's below today's stop."""
    return next(level for first, level in reversed(_stops(plan)) if first <= day)


def due(plan: dict, today: date, earnings: date | None) -> list[str]:
    """Why a hold plan sells today, whatever the price: its sessions are up, or it reports before the next close."""
    out = []
    if sessions.between(date.fromisoformat(plan["opened"][:10]), today) >= plan["hold"]:
        out.append("HOLD_DONE")
    if plan["earnings"] == "sell_before" and earnings and today <= earnings <= sessions.after(today, 1):
        out.append("EARNINGS_SOON")
    return out
