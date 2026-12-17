"""The option for an in-play pick. The strategy trades options only: the read, the gate and the opening range
still decide whether and when; this decides which option, or none.

At the entry (the stock breaks its opening range), Claude quotes the chain for the nearest expiry at least
`min_option_dte` days out and passes it in as JSON; `fp opt pick` compares two moves, in % of the stock price:

    implied   the at-the-money call's IV over one trading day: IV x sqrt(1/252). It's one standard deviation of
              the day's move, which is what the option price assumes for a hold of under a day. The straddle's
              price over the stock price (the move priced in to expiry) is logged beside it
    expected  the read's expected_move_pct: how far the news justifies the stock moving by the 15:50 exit

and prices what each choice costs to get in and out of:

    call      long the at-the-money call (the listed strike nearest the stock), when the expected move beats the
              implied one and the call's expected gain (delta x stock x expected move) beats its cost: the whole
              bid/ask spread (in at the mid and out at the bid is about half of it each way; counted whole to stay
              on the cautious side) plus a day of theta
    spread    otherwise a call debit spread: long that call, short the listed strike nearest the stock x (1 +
              expected move), when its expected gain (net delta x stock x expected move, capped at what the spread
              can pay) beats both legs' spreads and its net theta
    none      neither clears its cost, the read has no expected move, or the options are thin: the at-the-money
              call's bid/ask spread is over MAX_SPREAD_PCT of its mid, or its open interest (when the chain
              gives it) is under MIN_OPEN_INTEREST

Size: a loss at the stock's stop costs about net delta x (stock - stop) per share plus the spread to get out,
never more than the debit; contracts = sizing.OPTION_RISK_PCT of the account over that, and never more debit than
the hook's option cap (max_option_premium_pct). No contracts is no trade. The limit is the mid, rounded up to the
tick. Every pick is logged to private/logs/options.jsonl, with the reason when there's no trade; `fp opt summary`
lines the picks up with the journal's exits.
"""

import json
import math
from datetime import date, datetime
from pathlib import Path

from . import paths, sizing, winprob

LOG = paths.LOGS / "options.jsonl"
DAY_FRACTION = 1 / 252  # one trading day of a year's volatility
MAX_SPREAD_PCT = 10.0   # the at-the-money call's bid/ask spread, % of its mid: wider is too thin to trade
MIN_OPEN_INTEREST = 100


def tick(price: float) -> float:
    """Robinhood's equity-option tick: $0.05 at $3 and above, $0.01 below."""
    return 0.05 if price >= 3 else 0.01


def round_up(price: float, step: float) -> float:
    """`price` rounded up to the next `step` (an option's price increment)."""
    return round(math.ceil(round(price / step, 6)) * step, 2)


def _check_chain(chain: dict, spot: float) -> list[dict]:
    calls = chain.get("calls") or []
    if not calls:
        raise ValueError("the chain needs calls: [{strike, bid, ask, iv, delta, theta}, ...]")
    for c in calls:
        missing = [f for f in ("strike", "bid", "ask", "iv", "delta", "theta") if c.get(f) is None]
        if missing:
            raise ValueError(f"call {c.get('strike')}: missing {', '.join(missing)}")
        if not 0 <= c["bid"] <= c["ask"] or c["ask"] <= 0:
            raise ValueError(f"call {c['strike']}: bid {c['bid']} / ask {c['ask']} isn't a quote")
    if spot <= 0:
        raise ValueError("the stock price must be positive")
    return sorted(calls, key=lambda c: c["strike"])


def _candidate(kind: str, key: str, legs: list[dict], net_delta: float, bid: float, ask: float, theta: float,
               spread_cost: float, spot: float, move: float, max_value: float | None) -> dict:
    mid = (bid + ask) / 2
    limit = round_up(mid, 0.01 if kind == "spread" else tick(mid))
    gain = net_delta * spot * move / 100
    if max_value is not None:  # a spread can't pay more than its width less what it cost
        gain = min(gain, max_value - limit)
    cost = spread_cost + abs(theta)
    return {"kind": kind, "key": key, "legs": legs, "bid": round(bid, 4), "ask": round(ask, 4), "limit": limit,
            "net_delta": round(net_delta, 4), "spread_cost": round(spread_cost * 100, 2),
            "theta": round(theta * 100, 2), "expected_gain": round(gain * 100, 2),
            "edge": round((gain - cost) * 100, 2)}


def pick(read: dict, chain: dict, spot: float, stop: float, account: float, max_option_pct: float,
         min_dte: int, today: date | None = None, risk_pct: float = sizing.OPTION_RISK_PCT) -> dict:
    """The option to trade for a read that passed the gate, or none with the reason. Per-contract dollars."""
    today = today or date.today()
    calls = _check_chain(chain, spot)
    expiration = date.fromisoformat(chain["expiration"])
    if (expiration - today).days < min_dte:
        raise ValueError(f"expiry {expiration} is {(expiration - today).days} days out; the minimum is {min_dte}")
    if not stop < spot:
        raise ValueError(f"the stop {stop} must be below the stock price {spot}")
    sym = read["ticker"].upper()
    atm = min(calls, key=lambda c: (abs(c["strike"] - spot), c["strike"]))
    implied = round(atm["iv"] * math.sqrt(DAY_FRACTION) * 100, 2)
    put = chain.get("put")
    straddle = None
    if put and put.get("strike") == atm["strike"] and put.get("ask"):
        straddle = round(((atm["bid"] + atm["ask"]) / 2 + (put["bid"] + put["ask"]) / 2) / spot * 100, 2)
    move = read.get("expected_move_pct")
    out = {"symbol": sym, "spot": spot, "stop": stop, "expiration": expiration.isoformat(), "atm_strike": atm["strike"],
           "iv": atm["iv"], "implied_move_pct": implied, "straddle_move_pct": straddle, "expected_move_pct": move}
    mid = (atm["bid"] + atm["ask"]) / 2
    spread_pct = round((atm["ask"] - atm["bid"]) / mid * 100, 1) if mid else None
    out["atm_spread_pct"], out["atm_open_interest"] = spread_pct, atm.get("open_interest")
    if move is None:
        return {**out, "choice": "none", "reason": "the read has no expected_move_pct"}
    if spread_pct is None or spread_pct > MAX_SPREAD_PCT:
        return {**out, "choice": "none",
                "reason": f"thin options: the {atm['strike']:g} call's spread is {spread_pct}% of its mid "
                          f"(max {MAX_SPREAD_PCT:g}%)"}
    if atm.get("open_interest") is not None and atm["open_interest"] < MIN_OPEN_INTEREST:
        return {**out, "choice": "none",
                "reason": f"thin options: the {atm['strike']:g} call's open interest is {atm['open_interest']} "
                          f"(min {MIN_OPEN_INTEREST})"}

    exp = expiration.isoformat()
    call = _candidate("call", f"{sym} {exp} {atm['strike']:g}C", [atm], atm["delta"], atm["bid"], atm["ask"],
                      atm["theta"], atm["ask"] - atm["bid"], spot, move, None)
    target = spot * (1 + move / 100)
    above = [c for c in calls if c["strike"] > atm["strike"]]
    spread = None
    if above:
        short = min(above, key=lambda c: (abs(c["strike"] - target), c["strike"]))
        spread = _candidate("spread", f"{sym} {exp} {atm['strike']:g}/{short['strike']:g}C", [atm, short],
                            atm["delta"] - short["delta"], max(atm["bid"] - short["ask"], 0.0),
                            atm["ask"] - short["bid"], atm["theta"] - short["theta"],
                            (atm["ask"] - atm["bid"]) + (short["ask"] - short["bid"]), spot, move,
                            short["strike"] - atm["strike"])
    out["candidates"] = {"call": call, "spread": spread}

    if move > implied and call["edge"] > 0:
        chosen, why = call, f"expected {move:g}% beats implied {implied:g}% and the call clears its costs"
    elif spread and spread["edge"] > 0:
        chosen = spread
        why = (f"expected {move:g}% doesn't beat implied {implied:g}%" if move <= implied else
               "the call doesn't clear its costs") + "; the spread does"
    else:
        reasons = []
        if move <= implied:
            reasons.append(f"expected {move:g}% doesn't beat implied {implied:g}%")
        elif call["edge"] <= 0:
            reasons.append(f"the call's edge is ${call['edge']:g}")
        reasons.append(f"the spread's edge is ${spread['edge']:g}" if spread else "no strike above for a spread")
        return {**out, "choice": "none", "reason": "; ".join(reasons)}

    debit = chosen["limit"] * 100
    loss_at_stop = max(min(debit, chosen["net_delta"] * (spot - stop) * 100 + chosen["spread_cost"]), 0.01)
    size = sizing.option_contracts(account, loss_at_stop, risk_pct)
    cap = account * max_option_pct / 100
    contracts = min(size["contracts"], math.floor(cap / debit))
    sized = {"debit_per_contract": round(debit, 2), "loss_at_stop_per_contract": round(loss_at_stop, 2),
             "risk_budget": size["risk_budget"], "option_cap": round(cap, 2), "contracts": contracts,
             "max_loss": round(contracts * debit, 2), "est_loss_at_stop": round(contracts * loss_at_stop, 2)}
    if contracts < 1:
        why = (f"one contract's debit ${debit:,.2f} is over the option cap ${cap:,.2f}" if debit > cap else
               f"one contract's loss at the stop ${loss_at_stop:,.2f} is over the risk budget "
               f"${size['risk_budget']:,.2f}")
        return {**out, **sized, "choice": "none", "reason": why}
    return {**out, **sized, "choice": chosen["kind"], "key": chosen["key"], "limit": chosen["limit"], "reason": why}


def log(result: dict, rid: str, log_path: Path = LOG, now: datetime | None = None) -> dict:
    """Append one pick to the options log (without the full candidate list) and return the row."""
    row = {"id": rid, "date": rid.split("/")[0], "time": (now or datetime.now()).isoformat(timespec="seconds"),
           **{k: v for k, v in result.items() if k != "candidates"},
           "edges": {k: (c or {}).get("edge") for k, c in (result.get("candidates") or {}).items()}}
    paths.ensure(log_path.parent)
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")
    return row


def load(log_path: Path = LOG) -> list[dict]:
    """Every logged pick, oldest first."""
    if not log_path.exists():
        return []
    return [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]


def summary(rows: list[dict], journal: list[dict], today: date | None = None) -> dict:
    """Picks by choice, each with how many traded and closed, wins and P/L (from the journal, as the win-chance
    log reads it), and the mean expected and implied moves: does trading the gap between them pay?"""
    last = {}
    for r in rows:  # a re-pick of the same read (the first try said no, the breakout came later) replaces it
        last[r["id"]] = r
    out = {}
    for choice in ("call", "spread", "none"):
        group = [r for r in last.values() if r["choice"] == choice]
        results = [winprob.outcome(r, journal, today) for r in group]
        closed = [o for o in results if o["status"] == "closed"]
        moves = [(r["expected_move_pct"], r["implied_move_pct"]) for r in group if r.get("expected_move_pct") is not None]
        out[choice] = {"picks": len(group), "traded": sum(o["status"] in ("open", "closed") for o in results),
                       "closed": len(closed), "wins": sum(o["won"] for o in closed),
                       "pnl": round(sum(o["pnl"] for o in closed), 2),
                       "mean_expected_pct": round(sum(e for e, _ in moves) / len(moves), 2) if moves else None,
                       "mean_implied_pct": round(sum(i for _, i in moves) / len(moves), 2) if moves else None}
    return {"picks": len(last), "by_choice": out}
