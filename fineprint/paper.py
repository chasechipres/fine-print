"""Paper trading: a simulated account that takes the orders the strategy would send to Robinhood. Shares only.

While private/state/paper_account.json is active, the hook refuses every real order. The file syncs through the private
repo. Robinhood is still the data source: the hook records the
bid and ask of every get_equity_quotes answer (`record_quotes`), and orders fill at those while they're fresh (`quotes`).

The same guardrails apply as to a real order (blocked symbols, size and daily caps against the paper account's
value, an exit plan before an entry, the daily loss stop and the drawdown pause), plus two kill switches that only
the paper account has for now: the weekly loss stop (dailyloss.py, max_weekly_loss_pct) and the setup drawdown
stop (setupstop.py).

Fills:
- market and limit orders fill at once, buys at the ask and sells at the bid. A limit the quote doesn't meet is refused.
- a sell stop (stop_market) rests until `fill_stop`, when the caller has seen in the day's prices that it was touched, or
  until it's cancelled. It reserves its shares, as Robinhood does: cancel it before selling them.
Every fill keeps the bid and ask it was filled against, for `costs` (`fp paper costs`).
"""

import json
from datetime import date, datetime, timedelta
from pathlib import Path

from . import dailyloss, exits, guardrails, paths, setupstop

PAPER = paths.STATE / "paper_account.json"
QUOTES = paths.STATE / "quotes.json"  # on this machine only
QUOTE_MIN = 2  # minutes a recorded quote can be traded on
TYPES = ("market", "limit", "stop_market")


def active(path: Path | None = None) -> bool:
    """Whether paper trading is on here (the hook then refuses every real order)."""
    path = path or PAPER
    return path.exists() and json.loads(path.read_text()).get("active", False)


def load(path: Path | None = None) -> dict:
    """The paper account; raises ValueError when paper trading hasn't been started on this machine."""
    path = path or PAPER
    if not path.exists():
        raise ValueError("paper trading isn't started here: `fp sync --pull` if another machine started it, else "
                         "`fp paper start --cash 1500`")
    return json.loads(path.read_text())


def save(state: dict, path: Path | None = None) -> None:
    """Write the paper account back."""
    path = path or PAPER
    paths.ensure(path.parent)
    path.write_text(json.dumps(state, indent=2))


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def start(cash: float, path: Path | None = None, now: str | None = None, restart: bool = False) -> dict:
    """Start the paper account with `cash`. restart=True (the owner's call: it ends the current run) replaces an
    existing account that holds nothing and has no open orders; the old run's summary is kept in `previous`, so
    its result isn't lost, and the daily loss baseline and the drawdown peak start again from `cash`."""
    path = path or PAPER
    if cash <= 0:
        raise ValueError("starting cash must be positive")
    previous = []
    if path.exists():
        old = load(path)
        if not restart:
            raise ValueError(f"{path.name} already exists; paper trading started {old['started']} "
                             "(the owner restarts it with --restart)")
        if old["positions"] or any(o["state"] == "open" for o in old["orders"]):
            raise ValueError("the paper account still holds positions or open orders; close them first")
        previous = old.get("previous", []) + [{"started": old["started"], "ended": now or _now(),
                                               "starting_cash": old["starting_cash"], "final_value": value(old),
                                               "closed": len(old.get("closed", []))}]
    now = now or _now()
    state = {"active": True, "started": now, "starting_cash": cash, "cash": cash, "positions": {},
             "orders": [], "next_id": 1, "value": None}
    if previous:
        state["previous"] = previous
    state["value"] = dailyloss.record(None, cash, now[:10], now)
    save(state, path)
    return state


def record_quotes(got: dict[str, tuple[float, float]], now: datetime, path: Path | None = None) -> None:
    """Keep these quotes with the time they came in, and drop the ones that got too old."""
    path = path or QUOTES
    if not got or not paths.ready(path):
        return
    fresh = quotes(now, path)
    rows = {k: row for k, row in _recorded(path).items() if k in fresh}
    paths.ensure(path.parent)
    path.write_text(json.dumps({**rows, **{k: [*v, now.isoformat(timespec="seconds")] for k, v in got.items()}}))


def _recorded(path: Path) -> dict[str, list]:
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, ValueError):
        return {}


def quotes(now: datetime, path: Path | None = None, typed=()) -> dict[str, tuple[float, float]]:
    """{symbol: (bid, ask)} for the quotes recorded in the last QUOTE_MIN minutes. typed: SYMBOL=BID,ASK strings, used only on
    a day when the hook hasn't read a single quote (`hook_reads`): a change in Robinhood's answer then can't stop the day."""
    path = path or QUOTES
    if typed and not hook_reads(now, path):
        return parse_quotes(typed)
    return {k: (bid, ask) for k, (bid, ask, at) in _recorded(path).items()
            if timedelta() <= now - datetime.fromisoformat(at) <= timedelta(minutes=QUOTE_MIN)}


def hook_reads(now: datetime, path: Path | None = None) -> bool:
    """Whether the hook has read a quote today."""
    return any(at[:10] == now.date().isoformat() for _, _, at in _recorded(path or QUOTES).values())


def parse_quotes(items) -> dict[str, tuple[float, float]]:
    """Parse SYMBOL=BID,ASK strings into {SYMBOL: (bid, ask)}."""
    out = {}
    for item in items:
        k, _, v = item.rpartition("=")
        bid, ask = (float(x) for x in v.split(","))
        if not 0 < bid <= ask:
            raise ValueError(f"{k}: bid {bid} and ask {ask} can't be a quote")
        out[k.strip().upper()] = (bid, ask)
    return out


def value(state: dict) -> float:
    """The account's value: cash plus every position at its mark."""
    return round(state["cash"] + sum(p["qty"] * p["mark"] for p in state["positions"].values()), 2)


def _mark(state: dict, quotes: dict) -> None:
    for k, p in state["positions"].items():
        if k in quotes:
            bid, ask = quotes[k]
            p["mark"] = round((bid + ask) / 2, 4)


def _record_value(state: dict, now: str) -> None:
    state["value"] = dailyloss.record(state.get("value"), value(state), now[:10], now)


def _ledger_today(state: dict, today: str) -> list[dict]:
    """Today's buys as the daily caps count them."""
    return [{"opening": True, "cost_usd": o["qty"] * o["fill_price"]} for o in state["orders"]
            if o["placed"][:10] == today and o["side"] == "buy" and o["state"] == "filled"]


def _reserved(state: dict, key: str) -> float:
    return sum(o["qty"] for o in state["orders"] if o["key"] == key and o["side"] == "sell" and o["state"] == "open")


def _fill_price(o: dict, bid: float, ask: float) -> float | None:
    """The price a market or limit order fills at against the quote, or None when it misses its limit."""
    buy, limit = o["side"] == "buy", o["limit"]
    px = ask if buy else bid
    return px if o["type"] == "market" or (px <= limit if buy else px >= limit) else None


def _apply_fill(state: dict, o: dict, px: float, now: str, quote: tuple[float, float]) -> dict:
    key, px = o["key"], round(px, 4)
    o.update(state="filled", fill_price=px, filled=now, bid=quote[0], ask=quote[1])  # the quote is for costs()
    pos = state["positions"].get(key)
    if o["side"] == "buy":
        if pos:
            qty = pos["qty"] + o["qty"]
            pos["avg_cost"] = round((pos["avg_cost"] * pos["qty"] + px * o["qty"]) / qty, 4)
            pos["qty"] = qty
        else:
            state["positions"][key] = {"qty": o["qty"], "avg_cost": px, "mark": px, "opened": now}
        state["cash"] = round(state["cash"] - px * o["qty"], 2)
        return {"order": o["id"], "filled": key, "side": "buy", "qty": o["qty"], "price": px}
    pnl = round((px - pos["avg_cost"]) * o["qty"], 2)
    pnl_pct = round((px / pos["avg_cost"] - 1) * 100, 2)
    o.update(pnl=pnl, pnl_pct=pnl_pct)
    state["cash"] = round(state["cash"] + px * o["qty"], 2)
    pos["qty"] -= o["qty"]
    pos["realized"] = round(pos.get("realized", 0) + pnl, 2)
    pos["cost_sold"] = round(pos.get("cost_sold", 0) + pos["avg_cost"] * o["qty"], 2)
    res = {"order": o["id"], "filled": key, "side": "sell", "qty": o["qty"], "price": px, "pnl": pnl, "pnl_pct": pnl_pct}
    if pos["qty"] <= 0:
        # The whole position's P/L for the journal, across partial sales.
        res["position_closed"] = {"pnl": pos["realized"],
                                  "pnl_pct": round(pos["realized"] / pos["cost_sold"] * 100, 2)}
        state.setdefault("closed", []).append({**pos, "key": key, "closed": now})
        del state["positions"][key]
    return res


def order(key: str, side: str, qty: float, typ: str, limit: float | None = None, stop: float | None = None,
          quotes: dict | None = None, path: Path | None = None, cfg: dict | None = None, today: date | None = None,
          has_plan=exits.has_entry_plan, now: str | None = None, setup_stop=setupstop.check_symbol) -> dict:
    """Place a paper order: it fills now or is refused, except a sell stop, which rests."""
    path = path or PAPER
    state, now = load(path), now or _now()
    today, cfg, quotes = today or date.today(), cfg or guardrails.load(), quotes or {}
    key, side, typ = key.strip().upper(), side.lower(), typ.lower()
    if side not in ("buy", "sell") or typ not in TYPES:
        raise ValueError(f"side must be buy/sell and type one of {', '.join(TYPES)}")
    if qty <= 0:
        raise ValueError("quantity must be positive")
    if typ == "limit" and limit is None:
        raise ValueError("a limit order needs a limit")
    if typ == "stop_market" and (side == "buy" or stop is None):
        raise ValueError("a stop order is a sell with a stop price")
    if typ != "stop_market" and key not in quotes:
        raise ValueError(f"a {typ} order needs a quote for {key}")
    if side == "sell":
        held = state["positions"].get(key, {}).get("qty", 0)
        free = held - _reserved(state, key)
        if qty > free:
            raise ValueError(f"only {free:g} of {key} free to sell ({held:g} held, the rest reserved by its "
                             "resting stop: cancel it first)")
    o = {"id": state["next_id"], "key": key, "side": side, "qty": qty, "type": typ, "limit": limit, "stop": stop,
         "placed": now, "state": "open"}
    norm = {"symbol": key, "side": side, "type": typ, "quantity": qty, "limit_price": limit, "dollar_amount": None}
    ok, reason = guardrails.window(norm, guardrails.now_et())
    if not ok:
        return {"refused": reason}
    ok, reason = guardrails.check(cfg, norm, _ledger_today(state, now[:10]), today=today, account_value=value(state))
    if ok and side == "buy":
        if not has_plan(key):
            ok, reason = False, f"no exit plan for {key}"
        else:
            _mark(state, quotes)
            _record_value(state, now)
            lim = cfg["limits"]
            ok, why = dailyloss.check(state["value"], now[:10],
                                      lim.get("max_daily_loss_pct", dailyloss.DEFAULT_PCT),
                                      lim.get("max_drawdown_pct", dailyloss.DEFAULT_DRAWDOWN_PCT),
                                      lim.get("max_weekly_loss_pct", dailyloss.DEFAULT_WEEKLY_PCT))
            if ok:
                ok, why = setup_stop(key, state, cfg, now)
            reason = reason if ok else why
    px = _fill_price(o, *quotes[key]) if ok and typ != "stop_market" else None
    if ok and typ != "stop_market" and px is None:
        ok, reason = False, f"the {'ask' if side == 'buy' else 'bid'} misses the limit {limit:g}"
    if ok and side == "buy" and px * qty > state["cash"]:
        ok, reason = False, f"not enough paper cash: ${px * qty:,.2f} needed, ${state['cash']:,.2f} free"
    if not ok:
        return {"refused": reason}
    state["next_id"] += 1
    state["orders"].append(o)
    res = {"placed": o, "guardrails": reason}
    if px is not None:
        res["fill"] = _apply_fill(state, o, px, now, quotes[key])
    _mark(state, quotes)
    _record_value(state, now)
    save(state, path)
    return res


def cancel(symbol: str, path: Path | None = None, now: str | None = None) -> dict:
    """Cancel the resting stop on `symbol`."""
    path = path or PAPER
    state = load(path)
    hit = [o for o in state["orders"] if o["state"] == "open" and o["key"] == symbol.strip().upper()]
    if not hit:
        raise ValueError(f"no open paper order for {symbol!r}")
    for o in hit:
        o.update(state="cancelled", cancelled=now or _now())
    save(state, path)
    return {"cancelled": [o["id"] for o in hit]}


def fill_stop(symbol: str, px: float, path: Path | None = None, now: str | None = None) -> dict:
    """Fill the resting sell stop on `symbol` at px: the caller saw in the day's bars that the stop was touched, and
    worked out the price (the stop, or the open when the stock gapped below it)."""
    path = path or PAPER
    state, now = load(path), now or _now()
    o = next((o for o in state["orders"] if o["state"] == "open" and o["key"] == symbol.upper()
              and o["side"] == "sell" and o["type"] == "stop_market"), None)
    if not o:
        raise ValueError(f"no resting stop on {symbol.upper()}")
    o["triggered"] = now
    fill = _apply_fill(state, o, px, now, (px, px))
    _record_value(state, now)
    save(state, path)
    return fill


def move_stop(symbol: str, stop: float, path: Path | None = None) -> None:
    """Raise the resting sell stop on `symbol`, if there is one. Never lowers it."""
    path = path or PAPER
    state = load(path)
    for o in state["orders"]:
        if o["state"] == "open" and o["key"] == symbol.upper() and o["type"] == "stop_market" and o["stop"] < stop:
            o["stop"] = stop
    save(state, path)


def split(symbol: str, ratio: float, path: Path | None = None) -> dict:
    """Apply a stock split to the position and its resting orders (2.0 for a 2-for-1): `ratio` times the shares, at
    1/ratio of the prices. The position's worth doesn't change."""
    path = path or PAPER
    state, key = load(path), symbol.upper()
    pos = state["positions"][key]
    for x in [pos] + [o for o in state["orders"] if o["key"] == key and o["state"] == "open"]:
        x["qty"] = round(x["qty"] * ratio, 6)
        for f in ("avg_cost", "mark", "stop"):
            if x.get(f):
                x[f] = round(x[f] / ratio, 4)
    save(state, path)
    return pos


def summary(state: dict) -> dict:
    """The account at a glance: cash, value and return since the start, positions, open orders and the
    values the loss stops use."""
    v = value(state)
    start_cash = state["starting_cash"]
    return {"started": state["started"], "starting_cash": start_cash, "cash": state["cash"], "value": v,
            "return_pct": round((v / start_cash - 1) * 100, 2),
            "positions": {k: {"qty": p["qty"], "avg_cost": p["avg_cost"], "mark": p["mark"],
                              "unrealized": round((p["mark"] - p["avg_cost"]) * p["qty"], 2)}
                          for k, p in state["positions"].items()},
            "open_orders": [o for o in state["orders"] if o["state"] == "open"],
            "day": {"start_value": state["value"]["start_value"], "peak_value": state["value"]["peak_value"],
                    "week_start_value": state["value"].get("week_start_value")}}


def costs(state: dict) -> dict:
    """What crossing the spread cost each closed position, as % of what was paid for it (a stop's fill counts none), next to
    its P/L, which already includes it. Changes nothing."""
    by: dict[str, list[dict]] = {}
    for o in state["orders"]:
        if o["state"] == "filled" and o["key"] not in state["positions"]:
            by.setdefault(o["key"], []).append(o)
    rows = []
    for key, orders in by.items():
        paid = sum(o["fill_price"] * o["qty"] for o in orders if o["side"] == "buy")
        half = sum((o["ask"] - o["bid"]) / 2 * o["qty"] for o in orders)
        rows.append({"key": key, "closed": max(o["filled"] for o in orders if o["side"] == "sell"),
                     "pnl": round(sum(o.get("pnl", 0) for o in orders), 2), "spread_pct_of_cost": round(half / paid * 100, 2)})
    return {"positions": len(rows), "pnl": round(sum(r["pnl"] for r in rows), 2),
            "mean_spread_pct_of_cost": round(sum(r["spread_pct_of_cost"] for r in rows) / len(rows), 2) if rows else None,
            "rows": rows}


def status(quotes: dict | None = None, path: Path | None = None, now: str | None = None) -> dict:
    """The account summary, after marking positions to `quotes` when they're given."""
    path = path or PAPER
    state, now = load(path), now or _now()
    if quotes:
        _mark(state, quotes)
        _record_value(state, now)
        save(state, path)
    return summary(state)
