"""Structured exit plans (private/state/plans.json) and the exit check behind every exit.

A plan is written before entry with `fp plan add` and closed after the exit with `fp plan close`.
Stops and targets are levels on the UNDERLYING, with a direction: bullish positions (shares, long calls,
call debit spreads) stop out below and take profit above; bearish ones (long puts, put debit spreads) the
reverse. The hook refuses opening orders for symbols without an open plan.

A hold plan (`add_hold`, what Drift uses) has no target: it sells after a set number of sessions (`extend` adds more),
before an earnings report unless the plan says to hold through it, or at a wide safety stop that only moves up.
"""

import json
from datetime import date, datetime, timedelta
from pathlib import Path

from . import leveraged, paths, sessions

PLANS = paths.STATE / "plans.json"
EXPIRY_EXIT_DAYS = 2  # close options this many days or fewer before expiry unless the thesis is playing out
MIN_REWARD_RISK = 1.5  # |target - price| / |price - stop| on the underlying, required for a new entry
EARNINGS_EXIT_DAYS = 3  # flag holdings whose earnings report is this many trading days away or fewer
SHARE_TIME_STOP_DAYS = 10  # shares that haven't reached 1R (stop still below breakeven) after this many trading days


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


def has_open_plan(symbol: str, path: Path = PLANS) -> bool:
    """Whether `symbol` has an open plan."""
    return any(p["symbol"] == symbol.upper() for p in open_plans(load(path)))


def has_entry_plan(symbol: str, path: Path = PLANS) -> bool:
    """An open plan that allows a new entry: not one rebuilt with --existing for a position already held."""
    return any(p["symbol"] == symbol.upper() and not p.get("existing") for p in open_plans(load(path)))


def reward_risk(direction: str, price: float, stop: float, target: float) -> float:
    """Distance to the target over distance to the stop from `price`; raises ValueError unless price sits between them
    on the plan's side."""
    bull = direction == "bullish"
    if (bull and not stop < price < target) or (not bull and not target < price < stop):
        raise ValueError(f"price {price} must be between the stop {stop} and the target {target}")
    return round(abs(target - price) / abs(price - stop), 2)


def add(symbol: str, asset: str, direction: str, stop: float, target: float, thesis: str,
        expiration: str | None = None, premium_stop: float | None = None, path: Path = PLANS,
        price: float | None = None, existing: bool = False) -> dict:
    """price is the underlying's current price: a new entry needs reward:risk >= MIN_REWARD_RISK from it.
    existing=True rebuilds the plan for a position already held and skips that check."""
    symbol = symbol.upper()
    if direction not in ("bullish", "bearish"):
        raise ValueError("direction must be bullish or bearish")
    if (direction == "bullish" and not stop < target) or (direction == "bearish" and not stop > target):
        raise ValueError(f"{direction} plan needs stop {'below' if direction == 'bullish' else 'above'} target")
    if asset == "option":
        if not expiration:
            raise ValueError("option plans need --expiration")
        date.fromisoformat(expiration)
    elif asset != "stock":
        raise ValueError("asset must be stock or option")
    rr = None
    if not existing:
        if price is None:
            raise ValueError("a new plan needs the underlying's current price (--price)")
        rr = reward_risk(direction, price, stop, target)
        if rr < MIN_REWARD_RISK:
            raise ValueError(f"reward:risk {rr} from {price} is below {MIN_REWARD_RISK}")
    plans = load(path)
    if any(p["symbol"] == symbol for p in open_plans(plans)):
        raise ValueError(f"{symbol} already has an open plan; close it first")
    plan = {"symbol": symbol, "asset": asset, "direction": direction, "stop": stop, "target": target,
            "expiration": expiration, "premium_stop": premium_stop, "price": price, "reward_risk": rr,
            "existing": existing, "thesis": thesis, "status": "open",
            "opened": datetime.now().isoformat(timespec="seconds")}
    fund = leveraged.underlying(symbol) if asset == "stock" else None
    if fund:  # levels and price are the underlying's; the exit check quotes it
        plan.update(underlying=fund[0], leverage=fund[1])
    plans.append(plan)
    save(plans, path)
    return plan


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
    plan = {"symbol": symbol, "asset": "stock", "direction": "bullish", "stop": round(stop, 4), "target": None,
            "hold": hold, "earnings": earnings, "expiration": None, "price": price, "existing": False,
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
    if plan.get("stop_before"):
        plan["stop_before"] = round(plan["stop_before"] / ratio, 4)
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
    """Tighten an open plan's underlying stop (up for bullish, down for bearish). Never loosens it. since: the first
    day (YYYY-MM-DD) whose prices count against the new level; until then the old one (`stop_before`) holds."""
    plans = load(path)
    for p in open_plans(plans):
        if p["symbol"] == symbol.upper():
            bull = p["direction"] == "bullish"
            if (bull and stop <= p["stop"]) or (not bull and stop >= p["stop"]):
                raise ValueError(f"new stop {stop} doesn't tighten the current {p['stop']}; stops only move "
                                 f"{'up' if bull else 'down'}")
            p.setdefault("initial_stop", p["stop"])
            if since:
                p.update(stop_since=since, stop_before=p["stop"])
            p["stop"] = stop
            save(plans, path)
            return p
    raise ValueError(f"no open plan for {symbol.upper()}")


def at_one_r(plan: dict, price: float) -> bool:
    """1R in profit from the plan's entry while the stop is still below breakeven: time to raise it."""
    entry = plan.get("price")
    stop = plan.get("initial_stop", plan["stop"])
    if entry is None:
        return False
    bull = plan["direction"] == "bullish"
    risk = abs(entry - stop)
    at_breakeven = plan["stop"] >= entry if bull else plan["stop"] <= entry
    return not at_breakeven and (price >= entry + risk if bull else price <= entry - risk)


def trading_days_until(day: date, today: date) -> int:
    """Weekdays from today (exclusive) through day (inclusive); holidays aren't counted out."""
    return sum(1 for n in range(1, (day - today).days + 1) if (today + timedelta(days=n)).weekday() < 5)


def evaluate(plan: dict, price: float | None, today: date, earnings: date | None = None) -> list[str]:
    """Signals for one plan: STOP_HIT, TARGET_HIT, AT_1R, EXPIRING, EARNINGS_SOON, TIME_STOP, HOLD_DONE, NO_PRICE.
    Empty means hold."""
    out = []
    if plan.get("hold"):
        if price is None:
            out.append("NO_PRICE")
        elif price <= plan["stop"]:
            out.append("STOP_HIT")
        return out + due(plan, today, earnings)
    if price is None:
        out.append("NO_PRICE")
    else:
        bull = plan["direction"] == "bullish"
        if (bull and price <= plan["stop"]) or (not bull and price >= plan["stop"]):
            out.append("STOP_HIT")
        elif (bull and price >= plan["target"]) or (not bull and price <= plan["target"]):
            out.append("TARGET_HIT")
        elif at_one_r(plan, price):
            out.append("AT_1R")
    if plan["asset"] == "option" and (date.fromisoformat(plan["expiration"]) - today).days <= EXPIRY_EXIT_DAYS:
        out.append("EXPIRING")
    if earnings is not None and today <= earnings and trading_days_until(earnings, today) <= EARNINGS_EXIT_DAYS:
        out.append("EARNINGS_SOON")
    if time_stop(plan, today):
        out.append("TIME_STOP")
    return out


def due(plan: dict, today: date, earnings: date | None) -> list[str]:
    """Why a hold plan sells today, whatever the price: its sessions are up, or it reports before the next close."""
    out = []
    if sessions.between(date.fromisoformat(plan["opened"][:10]), today) >= plan["hold"]:
        out.append("HOLD_DONE")
    if plan["earnings"] == "sell_before" and earnings and today <= earnings <= sessions.after(today, 1):
        out.append("EARNINGS_SOON")
    return out


def time_stop(plan: dict, today: date) -> bool:
    """Shares held SHARE_TIME_STOP_DAYS trading days without reaching 1R (the stop never moved to breakeven)."""
    if plan["asset"] != "stock" or plan.get("price") is None or not plan.get("opened"):
        return False
    entry, bull = plan["price"], plan["direction"] == "bullish"
    at_breakeven = plan["stop"] >= entry if bull else plan["stop"] <= entry
    opened = date.fromisoformat(plan["opened"][:10])
    days = leveraged.TIME_STOP_DAYS if plan.get("leverage") else SHARE_TIME_STOP_DAYS
    return not at_breakeven and trading_days_until(today, opened) >= days


def last_price(symbol: str) -> float | None:
    """The latest 1-minute close from Yahoo, or None when it can't be had (it may lag the live quote)."""
    from .market import yahoo_symbol
    import yfinance as yf

    try:
        h = yf.Ticker(yahoo_symbol(symbol)).history(period="1d", interval="1m")
        return round(float(h["Close"].iloc[-1]), 2) if len(h) else None
    except Exception:
        return None


def earnings_date(symbol: str) -> date | None:
    """The next earnings date for `symbol`, or None when Yahoo doesn't list one."""
    from .market import next_earnings

    return next_earnings(symbol)


def check(prices: dict[str, float] | None = None, today: date | None = None, path: Path = PLANS,
          earnings=earnings_date) -> list[dict]:
    """The exit check: each open plan against its price (passed in, or Yahoo's), with its signals, or HOLD.

    A leveraged fund is quoted on its underlying; when both prices are passed, `fund_stop` says where the fund's
    resting stop belongs."""
    today = today or date.today()
    prices = {k.upper(): v for k, v in (prices or {}).items()}
    report = []
    for p in open_plans(load(path)):
        quoted = p.get("underlying") or p["symbol"]  # a leveraged fund's levels are on its stock
        passed = prices.get(quoted)
        px = passed or last_price(quoted)
        er = earnings(quoted)
        report.append({"symbol": p["symbol"], "underlying": p.get("underlying"), "asset": p["asset"],
                       "direction": p["direction"], "price": px,
                       "price_source": "passed" if passed else f"Yahoo (may lag; pass --price {quoted}=PX)",
                       "stop": p["stop"], "target": p["target"], "expiration": p["expiration"],
                       "earnings": er.isoformat() if er else None,
                       "signals": evaluate(p, px, today, er) or ["HOLD"]})
        fund_px = prices.get(p["symbol"]) if p.get("underlying") else None
        if fund_px and passed:  # where the fund's resting stop belongs for the plan's current stop on the stock
            report[-1]["fund_stop"] = leveraged.fund_level(fund_px, passed, p["stop"], p["leverage"])
    return report
