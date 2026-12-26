"""Paper trading: a simulated account that takes the orders the playbook would send to Robinhood.

While private/state/paper_account.json is active, the hook refuses every real place_equity_order /
place_option_order, and orders go through `fp paper order` instead. The file syncs through the private repo
(`fp init --fresh --cash N` starts it once, when a machine moves to fine-print). Robinhood is still the data
source: quotes come from get_equity_quotes / get_option_quotes and are passed in as `--quote KEY=BID,ASK`.

The same guardrails apply as to a real order (blocked symbols, size and daily caps against the paper account's
value, an exit plan before an entry, the daily loss stop and the drawdown pause), plus two kill switches that only
the paper account has for now: the weekly loss stop (dailyloss.py, max_weekly_loss_pct) and the setup drawdown
stop (setupstop.py).

Fills:
- market: buys at the ask, sells at the bid.
- limit, shares and funds: a buy fills at the ask once the ask is at or below the limit (a sell at the bid once
  the bid is at or above it); until then it rests.
- limit, options: a buy fills at min(limit, ask) once the limit is at or above the mid (liquid strikes fill at
  the mid); a sell at max(limit, bid) once the limit is at or below the mid.
- stop_market sell: triggers when the bid is at or below the stop, or a 1-minute bar's low since the last
  check touched it. It fills at the stop if price has come back above it, else at the bid (a gap fills worse).
- stop_limit sell: triggers the same way, then rests as a limit sell at its limit (it can get stuck, as on
  Robinhood).
- stop_limit buy (an opening-range breakout entry): triggers when the ask is at or above the stop, or a 1-minute
  bar's high since the last check touched it, then fills at the ask but never below the stop (a breakout that
  came back fills at its trigger) and never above the limit; past the limit it rests, as on Robinhood. Buy stops
  are stop_limit only: the hook needs a limit price to bound an opening order's cost.
Every fill keeps the bid and ask it was filled against, and `costs` (`fp paper costs`) shows what the closed positions
would have made at the ask and the bid instead.
A sell reserves the quantity, as Robinhood does: the resting stop must be cancelled before selling.
Positions are keyed by the stock symbol, or by the contract ("NVDA 2026-11-20 200C") for an option, or by the
spread ("NVDA 2026-11-20 200/210C": long the 200 call, short the 210) for a debit vertical spread. A spread is one
position: its quote is the net of its legs (bid = long bid - short ask, ask = long ask - short bid), passed as
`--quote` for each leg or for the spread itself, and it fills like an option at that net price.
"""

import functools
import json
import re
from datetime import date, datetime
from pathlib import Path

from . import dailyloss, exits, guardrails, paths, setupstop

PAPER = paths.STATE / "paper_account.json"
CONTRACT_RE = re.compile(r"^([A-Z.]+) (\d{4}-\d{2}-\d{2}) (\d+(?:\.\d+)?)([CP])$")
SPREAD_RE = re.compile(r"^([A-Z.]+) (\d{4}-\d{2}-\d{2}) (\d+(?:\.\d+)?)/(\d+(?:\.\d+)?)([CP])$")
TYPES = ("market", "limit", "stop_market", "stop_limit")


def active(path: Path | None = None) -> bool:
    """Whether paper trading is on here (the hook then refuses every real order)."""
    path = path or PAPER
    return path.exists() and json.loads(path.read_text()).get("active", False)


def load(path: Path | None = None) -> dict:
    """The paper account; raises ValueError when paper trading hasn't been started on this machine."""
    path = path or PAPER
    if not path.exists():
        raise ValueError("paper trading isn't started here: `fp sync --pull` if another machine started it, else "
                         "`fp paper start --cash 1500` (or `fp init --fresh --cash 1500` when moving from rh-gex-trader)")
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


def parse_key(key: str) -> dict:
    """A position key: a stock symbol, or an option contract "SYM YYYY-MM-DD STRIKE{C|P}"."""
    key = key.strip().upper()
    if m := SPREAD_RE.match(key):
        long_k, short_k, typ = float(m.group(3)), float(m.group(4)), m.group(5)
        if (typ == "C" and not long_k < short_k) or (typ == "P" and not long_k > short_k):
            raise ValueError(f"{key}: a debit spread is long the {'lower' if typ == 'C' else 'higher'} strike "
                             "(write it long/short)")
        leg = lambda k: f"{m.group(1)} {m.group(2)} {k:g}{typ}"
        return {"key": key, "symbol": m.group(1), "asset": "option", "mult": 100, "expiration": m.group(2),
                "option_type": "call" if typ == "C" else "put", "spread": True, "long_strike": long_k,
                "short_strike": short_k, "legs": (leg(long_k), leg(short_k))}
    if m := CONTRACT_RE.match(key):
        return {"key": key, "symbol": m.group(1), "asset": "option", "mult": 100, "expiration": m.group(2),
                "strike": float(m.group(3)), "option_type": "call" if m.group(4) == "C" else "put"}
    if " " in key:
        raise ValueError(f"bad contract {key!r}; write it as 'NVDA 2026-11-20 200C'")
    return {"key": key, "symbol": key, "asset": "stock", "mult": 1}


def parse_quotes(items) -> dict[str, tuple[float, float]]:
    """Parse SYMBOL=BID,ASK strings into {SYMBOL: (bid, ask)}."""
    out = {}
    for item in items or []:
        k, _, v = item.rpartition("=")
        bid, ask = (float(x) for x in v.split(","))
        if bid > ask:
            raise ValueError(f"{k}: bid {bid} is above ask {ask}")
        out[k.strip().upper()] = (bid, ask)
    return out


def with_spreads(quotes: dict, keys) -> dict:
    """quotes plus a net quote for each spread in keys that wasn't quoted itself but whose legs were."""
    out = dict(quotes)
    for key in keys:
        k = parse_key(key)
        if k.get("spread") and k["key"] not in out and all(leg in out for leg in k["legs"]):
            (lb, la), (sb, sa) = out[k["legs"][0]], out[k["legs"][1]]
            out[k["key"]] = (round(max(lb - sa, 0.0), 4), round(la - sb, 4))
    return out


def _keys(state: dict) -> set[str]:
    return set(state["positions"]) | {o["key"] for o in state["orders"] if o["state"] == "open"}


def value(state: dict) -> float:
    """The account's value: cash plus every position at its mark."""
    return round(state["cash"] + sum(p["qty"] * p["mark"] * p["mult"] for p in state["positions"].values()), 2)


def _mark(state: dict, quotes: dict) -> None:
    for k, p in state["positions"].items():
        if k in quotes:
            bid, ask = quotes[k]
            p["mark"] = round((bid + ask) / 2, 4)


def _record_value(state: dict, now: str) -> None:
    state["value"] = dailyloss.record(state.get("value"), value(state), now[:10], now)


def _normalized(o: dict) -> dict:
    """The order as guardrails.check reads a real one."""
    k = parse_key(o["key"])
    px = o.get("limit")
    if k["asset"] == "stock":
        return {"symbol": k["symbol"], "asset": "stock", "side": o["side"], "type": o["type"], "quantity": o["qty"],
                "limit_price": px, "dollar_amount": None, "debit_or_credit": None, "legs": []}
    effect = "open" if o["side"] == "buy" else "close"
    if k.get("spread"):
        other = "sell" if o["side"] == "buy" else "buy"
        legs = [{"option_type": k["option_type"], "strike": k["long_strike"], "expiration": k["expiration"],
                 "side": o["side"], "position_effect": effect, "ratio": 1},
                {"option_type": k["option_type"], "strike": k["short_strike"], "expiration": k["expiration"],
                 "side": other, "position_effect": effect, "ratio": 1}]
        return {"symbol": k["symbol"], "asset": "option", "side": o["side"], "type": o["type"], "quantity": o["qty"],
                "limit_price": px, "dollar_amount": None,
                "debit_or_credit": "debit" if o["side"] == "buy" else "credit", "legs": legs}
    leg = {"option_type": k["option_type"], "strike": k["strike"], "expiration": k["expiration"], "side": o["side"],
           "position_effect": effect, "ratio": 1}
    return {"symbol": k["symbol"], "asset": "option", "side": o["side"], "type": o["type"], "quantity": o["qty"],
            "limit_price": px, "dollar_amount": None, "debit_or_credit": "debit" if o["side"] == "buy" else "credit",
            "legs": [leg]}


def _ledger_today(state: dict, today: str) -> list[dict]:
    """Today's opening orders as the daily caps count them; a cancelled one counts only what filled."""
    rows = []
    for o in state["orders"]:
        if o["placed"][:10] != today or o["side"] != "buy":
            continue
        if o["state"] == "cancelled":
            continue
        rows.append({"opening": True, "cost_usd": o["qty"] * (o.get("fill_price") or o.get("limit") or 0)
                     * parse_key(o["key"])["mult"]})
    return rows


def _reserved(state: dict, key: str) -> float:
    return sum(o["qty"] for o in state["orders"] if o["key"] == key and o["side"] == "sell" and o["state"] == "open")


def _fill_price(o: dict, bid: float, ask: float, low: float | None = None,
                high: float | None = None) -> float | None:
    """The price this open order fills at against the quote (and the low or high since the last check), or None."""
    option = parse_key(o["key"])["asset"] == "option"
    mid = (bid + ask) / 2
    typ = o["type"]
    buy = o["side"] == "buy"
    if typ in ("stop_market", "stop_limit") and not o.get("triggered"):
        if buy and (ask >= o["stop"] or (high is not None and high >= o["stop"])):
            o["triggered"] = _now()
        elif not buy and (bid <= o["stop"] or (low is not None and low <= o["stop"])):
            o["triggered"] = _now()
        else:
            return None
        if typ == "stop_market":
            return o["stop"] if bid > o["stop"] else bid
    if typ == "stop_limit" and buy and not option:
        px = max(ask, o["stop"])
        return px if px <= o["limit"] else None
    if typ == "market":
        return ask if o["side"] == "buy" else bid
    lim = o["limit"]
    if o["side"] == "buy":
        if option:
            return min(lim, ask) if lim >= mid else None
        return ask if ask <= lim else None
    if option:
        return max(lim, bid) if lim <= mid else None
    return bid if bid >= lim else None


def _apply_fill(state: dict, o: dict, px: float, now: str, quote: tuple[float, float]) -> dict:
    k = parse_key(o["key"])
    px = round(px, 4)
    o.update(state="filled", fill_price=px, filled=now, bid=quote[0], ask=quote[1])  # the quote is for costs()
    pos = state["positions"].get(k["key"])
    if o["side"] == "buy":
        if pos:
            qty = pos["qty"] + o["qty"]
            pos["avg_cost"] = round((pos["avg_cost"] * pos["qty"] + px * o["qty"]) / qty, 4)
            pos["qty"] = qty
        else:
            state["positions"][k["key"]] = {"symbol": k["symbol"], "asset": k["asset"], "mult": k["mult"],
                                            "qty": o["qty"], "avg_cost": px, "mark": px, "opened": now}
        state["cash"] = round(state["cash"] - px * o["qty"] * k["mult"], 2)
        return {"order": o["id"], "filled": o["key"], "side": "buy", "qty": o["qty"], "price": px}
    pnl = round((px - pos["avg_cost"]) * o["qty"] * k["mult"], 2)
    pnl_pct = round((px / pos["avg_cost"] - 1) * 100, 2)
    o.update(pnl=pnl, pnl_pct=pnl_pct)
    state["cash"] = round(state["cash"] + px * o["qty"] * k["mult"], 2)
    pos["qty"] -= o["qty"]
    pos["realized"] = round(pos.get("realized", 0) + pnl, 2)
    pos["cost_sold"] = round(pos.get("cost_sold", 0) + pos["avg_cost"] * o["qty"] * k["mult"], 2)
    res = {"order": o["id"], "filled": o["key"], "side": "sell", "qty": o["qty"], "price": px, "pnl": pnl,
           "pnl_pct": pnl_pct}
    if pos["qty"] <= 0:
        # The whole position's P/L for `journal exit --pnl --pnl-pct`, across partial sales.
        res["position_closed"] = {"pnl": pos["realized"],
                                  "pnl_pct": round(pos["realized"] / pos["cost_sold"] * 100, 2)}
        state.setdefault("closed", []).append({**pos, "key": k["key"], "closed": now})
        del state["positions"][k["key"]]
    return res


def order(key: str, side: str, qty: float, typ: str, limit: float | None = None, stop: float | None = None,
          quotes: dict | None = None, path: Path | None = None, cfg: dict | None = None, today: date | None = None,
          has_plan=exits.has_entry_plan, now: str | None = None, setup_stop=setupstop.check_symbol) -> dict:
    """Place a paper order; fill it now if the quote allows, else it rests until `check`."""
    path = path or PAPER
    state, now = load(path), now or _now()
    today = today or date.today()
    k = parse_key(key)
    side, typ = side.lower(), typ.lower()
    if side not in ("buy", "sell") or typ not in TYPES:
        raise ValueError(f"side must be buy/sell and type one of {', '.join(TYPES)}")
    if qty <= 0 or (k["asset"] == "option" and qty != int(qty)):
        raise ValueError("quantity must be positive (whole contracts for options)")
    if typ in ("limit", "stop_limit") and limit is None:
        raise ValueError(f"a {typ} order needs --limit")
    if typ.startswith("stop") and stop is None:
        raise ValueError(f"a {typ} order needs --stop")
    if side == "buy" and (typ == "stop_market" or (typ == "stop_limit" and k["asset"] != "stock")):
        raise ValueError("buy stops are stop_limit orders on shares (the hook needs a limit to bound the cost)")
    if side == "buy" and typ == "stop_limit" and limit < stop:
        raise ValueError(f"a buy stop's limit {limit} must be at or above its stop {stop}")
    if side == "sell":
        held = state["positions"].get(k["key"], {}).get("qty", 0)
        free = held - _reserved(state, k["key"])
        if qty > free:
            raise ValueError(f"only {free:g} of {k['key']} free to sell ({held:g} held, the rest reserved by an "
                             "open sell order: cancel it first)")
    quotes = with_spreads(quotes or {}, _keys(state) | {k["key"]})
    o = {"id": state["next_id"], "key": k["key"], "side": side, "qty": qty, "type": typ, "limit": limit, "stop": stop,
         "placed": now, "state": "open"}
    norm = _normalized(o)
    ok, reason = guardrails.window(norm, guardrails.now_et())
    if not ok:
        return {"refused": reason}
    ok, reason = guardrails.check(cfg or guardrails.load(), norm, _ledger_today(state, now[:10]), today=today,
                                  account_value=value(state))
    if ok and side == "buy":
        if not has_plan(k["symbol"]):
            ok, reason = False, (f"no exit plan for {k['symbol']}; record one first with `fp plan add`")
        else:
            _mark(state, quotes)
            _record_value(state, now)
            lim = (cfg or guardrails.load())["limits"]
            ok, why = dailyloss.check(state["value"], now[:10],
                                      lim.get("max_daily_loss_pct", dailyloss.DEFAULT_PCT),
                                      lim.get("max_drawdown_pct", dailyloss.DEFAULT_DRAWDOWN_PCT),
                                      lim.get("max_weekly_loss_pct", dailyloss.DEFAULT_WEEKLY_PCT))
            if ok:
                ok, why = setup_stop(k["symbol"], state, cfg or guardrails.load(), now)
            reason = reason if ok else why
    if ok and side == "buy" and typ == "market" and k["key"] in quotes:
        cost = quotes[k["key"]][1] * qty * k["mult"]
        if cost > state["cash"]:
            ok, reason = False, f"not enough paper cash: ${cost:,.2f} needed, ${state['cash']:,.2f} free"
    if ok and side == "buy" and limit is not None and limit * qty * k["mult"] > state["cash"]:
        ok, reason = False, f"not enough paper cash: ${limit * qty * k['mult']:,.2f} needed, ${state['cash']:,.2f} free"
    if not ok:
        return {"refused": reason}
    if typ == "market" and k["key"] not in quotes:
        raise ValueError(f"a market order needs --quote {k['key']}=BID,ASK")
    state["next_id"] += 1
    state["orders"].append(o)
    res = {"placed": o, "guardrails": reason}
    if k["key"] in quotes:
        px = _fill_price(o, *quotes[k["key"]])
        if px is not None:
            res["fill"] = _apply_fill(state, o, px, now, quotes[k["key"]])
    _mark(state, quotes)
    _record_value(state, now)
    save(state, path)
    return res


def cancel(target: str, path: Path | None = None, now: str | None = None) -> dict:
    """Cancel an open order by id, or every open order for a key (symbol or contract)."""
    path = path or PAPER
    state = load(path)
    hit = [o for o in state["orders"] if o["state"] == "open"
           and (str(o["id"]) == target or o["key"] == target.strip().upper())]
    if not hit:
        raise ValueError(f"no open paper order matches {target!r}")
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
        for f in ("avg_cost", "mark", "limit", "stop"):
            if x.get(f):
                x[f] = round(x[f] / ratio, 4)
    save(state, path)
    return pos


def check(quotes: dict, path: Path | None = None, lows=None, highs=None, now: str | None = None) -> dict:
    """Run open orders against the quotes (and, for stops, each stock's 1-minute lows or highs since the last
    check: lows for sell stops, highs for buy stops)."""
    path = path or PAPER
    state, now = load(path), now or _now()
    quotes = with_spreads(quotes, _keys(state))
    since = state.get("checked") or state["started"]
    fills, stuck, entries = [], [], []
    for o in [o for o in state["orders"] if o["state"] == "open"]:
        if o["key"] not in quotes:
            continue
        low = high = None
        if o["type"].startswith("stop") and parse_key(o["key"])["asset"] == "stock":
            # A stop placed (or raised) mid-minute must not see that minute's earlier prices: start at the next
            # whole minute. A touch in the rest of that minute is caught only if it still shows in the quote.
            t0 = max(since, o["placed"])
            t0 = _next_minute(t0) if t0 == o["placed"] else t0
            if o["side"] == "sell" and lows:
                low = lows(o["key"], t0)
            elif o["side"] == "buy" and highs:
                high = highs(o["key"], t0)
        px = _fill_price(o, *quotes[o["key"]], low=low, high=high)
        if px is not None:
            fills.append(_apply_fill(state, o, px, now, quotes[o["key"]]))
        elif o.get("triggered"):
            # a protective stop that triggered without filling, or a breakout entry that ran past its limit
            (entries if o["side"] == "buy" else stuck).append(o["id"])
    _mark(state, quotes)
    _record_value(state, now)
    state["checked"] = now
    save(state, path)
    missing = sorted({o["key"] for o in state["orders"] if o["state"] == "open"} - set(quotes))
    return {"fills": fills, "stuck_stops": stuck, "entries_past_limit": entries, "no_quote": missing,
            **summary(state)}


def summary(state: dict) -> dict:
    """The account at a glance: cash, value and return since the start, positions, open orders and the
    values the loss stops use."""
    v = value(state)
    start_cash = state["starting_cash"]
    return {"started": state["started"], "starting_cash": start_cash, "cash": state["cash"], "value": v,
            "return_pct": round((v / start_cash - 1) * 100, 2),
            "positions": {k: {"qty": p["qty"], "avg_cost": p["avg_cost"], "mark": p["mark"],
                              "unrealized": round((p["mark"] - p["avg_cost"]) * p["qty"] * p["mult"], 2)}
                          for k, p in state["positions"].items()},
            "open_orders": [o for o in state["orders"] if o["state"] == "open"],
            "day": {"start_value": state["value"]["start_value"], "peak_value": state["value"]["peak_value"],
                    "week_start_value": state["value"].get("week_start_value")}}


def costs(state: dict) -> dict:
    """What trading cost each closed position, for judging how real the paper fills are: its P/L as filled, the P/L had
    every buy paid the ask and every sell got the bid, and the spread paid both ways as % of its cost. Positions with a
    fill from before the quotes were kept are left out. Changes nothing."""
    by: dict[str, list[dict]] = {}
    for o in state["orders"]:
        if o["state"] == "filled":
            by.setdefault(o["key"], []).append(o)
    rows, left_out = [], 0
    for key, orders in by.items():
        if key in state["positions"]:
            continue
        if any(o.get("ask") is None for o in orders):
            left_out += 1
            continue
        mult = parse_key(key)["mult"]
        buys, sells = ([o for o in orders if o["side"] == s] for s in ("buy", "sell"))
        total = lambda os, px: sum(px(o) * o["qty"] * mult for o in os)
        cost = total(buys, lambda o: o["fill_price"])
        half = total(orders, lambda o: (o["ask"] - o["bid"]) / 2)
        rows.append({"key": key, "closed": max(o["filled"] for o in sells),
                     "pnl": round(total(sells, lambda o: o["fill_price"]) - cost, 2),
                     "pnl_at_ask_and_bid": round(total(sells, lambda o: o["bid"]) - total(buys, lambda o: o["ask"]), 2),
                     "spread_pct_of_cost": round(half / cost * 100, 2)})
    return {"positions": len(rows), "without_quotes": left_out, "pnl": round(sum(r["pnl"] for r in rows), 2),
            "pnl_at_ask_and_bid": round(sum(r["pnl_at_ask_and_bid"] for r in rows), 2),
            "mean_spread_pct_of_cost": round(sum(r["spread_pct_of_cost"] for r in rows) / len(rows), 2) if rows else None,
            "rows": rows}


def status(quotes: dict | None = None, path: Path | None = None, now: str | None = None) -> dict:
    """The account summary, after marking positions to `quotes` when they're given."""
    path = path or PAPER
    state, now = load(path), now or _now()
    if quotes:
        quotes = with_spreads(quotes, _keys(state))
        _mark(state, quotes)
        _record_value(state, now)
        save(state, path)
    return summary(state)


def _next_minute(iso: str) -> str:
    """The ISO time rounded up to the whole minute (unchanged when it's already on one)."""
    from datetime import timedelta

    t = datetime.fromisoformat(iso)
    if t.second or t.microsecond:
        t = t.replace(second=0, microsecond=0) + timedelta(minutes=1)
    return t.isoformat(timespec="seconds")


@functools.lru_cache(maxsize=None)
def _yahoo_minute_bars(symbol: str) -> tuple:
    """One download per symbol per command: a check with an entry and a stop on the same stock reads it once."""
    from .market import bars

    return tuple(bars(symbol, "1m"))


def _bars_since(symbol: str, since: str, bars=None) -> list[dict]:
    """Yahoo's 1-minute bars from the minute of `since` (local ISO time) on. Minute bars keep the look-back tight
    both ways: a touch right after an order was placed counts, and a low from before a stop was placed or raised
    (at most the same minute) can't trigger it."""
    t0 = datetime.fromisoformat(since).astimezone().replace(second=0, microsecond=0)
    got = bars(symbol) if bars else _yahoo_minute_bars(symbol)
    return [b for b in got if b["start"] >= t0]


def yahoo_lows(symbol: str, since: str) -> float | None:
    """The lowest 1-minute low from `since` (local ISO time) to now, from Yahoo; None if unavailable."""
    lows = [b["low"] for b in _bars_since(symbol, since)]
    return min(lows) if lows else None


def yahoo_highs(symbol: str, since: str) -> float | None:
    """The highest 1-minute high from `since` (local ISO time) to now, from Yahoo; None if unavailable."""
    highs = [b["high"] for b in _bars_since(symbol, since)]
    return max(highs) if highs else None
