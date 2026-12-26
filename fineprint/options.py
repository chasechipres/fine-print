"""The option for an in-play pick. The strategy trades options only: the read, the gate and the opening range
still decide whether and when; this decides which option, or none.

At the entry (the stock breaks its opening range), Claude quotes the chain for the nearest expiry at least
`min_option_dte` days out and passes it in as JSON; `fp opt pick` compares two moves, in % of the stock price:

    implied   the at-the-money call's IV over one trading day: IV x sqrt(1/252). It's one standard deviation of
              the day's move, which is what the option price assumes for a hold of under a day. The straddle's
              price over the stock price (the move priced in to expiry) is logged beside it
    expected  the read's expected_move_pct: how far the stock should go by the 15:50 exit if the trade works, from its
              normal day and the news (moves.py)

and prices what each choice costs to get in and out of:

    call      long the at-the-money call (the listed strike nearest the stock), when the expected move beats the
              implied one and the call's expected gain (delta x stock x expected move) beats its cost: the whole
              bid/ask spread (in at the mid and out at the bid is about half of it each way; counted whole to stay
              on the cautious side) plus a day of theta
    spread    otherwise a call debit spread: long that call, short the listed strike nearest the stock x (1 +
              expected move), when its expected gain (net delta x stock x expected move, capped at what the spread
              can pay) beats both legs' spreads and its net theta
    none      neither clears its cost, the read has no expected move, or the options are thin (below)

Liquidity, checked on every leg that would be traded, before anything else is priced. Each failed check is a skip
with one line in the reason (and a "skip" row in private/logs/liquidity.jsonl): the contract, the leg, the check,
the value and the limit.

    spread_pct     the leg's bid/ask spread, % of its mid: over MAX_SPREAD_PCT on the long (at-the-money) call, or
                   over MAX_SHORT_SPREAD_PCT on a debit spread's short call (out of the money, so a lower price and
                   a wider spread in % for the same market)
    open_interest  under MIN_OPEN_INTEREST, or missing from the chain (no data is no trade)
    quote_age_s    the quote's `updated_at` is more than MAX_QUOTE_AGE_S old when the pick runs (a stale quote
                   can't price the entry). A missing or unreadable `updated_at` isn't a skip: the pick goes on
                   with a warning line (in `liquidity_warnings` and the liquidity log), since the quote source may
                   not give a time

A thin long call is no trade. A thin short call only takes the spread off the table: the call can still trade.

Size: a loss at the stock's stop costs about net delta x (stock - stop) per share plus the spread to get out,
never more than the debit; contracts = sizing.OPTION_RISK_PCT of the account over that, and never more debit than
the hook's option cap (max_option_premium_pct). No contracts is no trade. The limit is the mid, rounded up to the
tick. Every pick is logged to private/logs/options.jsonl, with the reason when there's no trade; `fp opt summary`
lines the picks up with the journal's exits.
"""

import json
import math
from datetime import date, datetime, timezone
from pathlib import Path

from . import paths, sizing, winprob

LOG = paths.LOGS / "options.jsonl"
LIQUIDITY_LOG = paths.LOGS / "liquidity.jsonl"
DAY_FRACTION = 1 / 252  # one trading day of a year's volatility
MAX_SPREAD_PCT = 10.0   # the at-the-money call's bid/ask spread, % of its mid: wider is too thin to trade
MAX_SHORT_SPREAD_PCT = 20.0  # a debit spread's short (out-of-the-money) call: cheaper, so a wider % for the same book
MIN_OPEN_INTEREST = 100  # on every leg; missing open interest counts as under it
MAX_QUOTE_AGE_S = 120    # a quote's updated_at this many seconds old is stale. No updated_at: a warning, not a skip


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


def _age_s(updated_at, now: datetime) -> float | None:
    """Seconds since a quote's updated_at (ISO 8601; no offset means UTC), or None when missing or unreadable."""
    if not isinstance(updated_at, str) or not updated_at.strip():
        return None
    try:
        t = datetime.fromisoformat(updated_at.strip())
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return max((now - t).total_seconds(), 0.0)


def liquidity(c: dict, contract: str, leg: str, max_spread_pct: float, now: datetime) -> list[dict]:
    """The three liquidity checks on one leg, each {contract, leg, check, value, limit, ok, line}. A failed
    check has ok False; a check that couldn't run (no quote time) has ok True and warn True."""
    mid = (c["bid"] + c["ask"]) / 2
    spread = round((c["ask"] - c["bid"]) / mid * 100, 1) if mid > 0 else None
    oi = c.get("open_interest")
    age = _age_s(c.get("updated_at"), now)
    age = round(age) if age is not None else None
    who = f"{contract} ({leg} leg)"
    checks = [
        ("spread_pct", spread, max_spread_pct, spread is not None and spread <= max_spread_pct,
         f"{who}: spread {spread}% of mid > max {max_spread_pct:g}%" if spread is not None
         else f"{who}: no mid (bid {c['bid']} / ask {c['ask']})"),
        ("open_interest", oi, MIN_OPEN_INTEREST, oi is not None and oi >= MIN_OPEN_INTEREST,
         f"{who}: open interest {oi} < min {MIN_OPEN_INTEREST}" if oi is not None
         else f"{who}: open interest missing (min {MIN_OPEN_INTEREST})"),
        ("quote_age_s", age, MAX_QUOTE_AGE_S, age is None or age <= MAX_QUOTE_AGE_S,
         f"{who}: quote {age}s old > max {MAX_QUOTE_AGE_S}s" if age is not None
         else f"{who}: quote time missing or unreadable, age not checked (max {MAX_QUOTE_AGE_S}s)"),
    ]
    out = []
    for check, value, limit, ok, line in checks:
        row = {"contract": contract, "leg": leg, "check": check, "value": value, "limit": limit, "ok": ok}
        if not ok:
            row["line"] = line
        elif check == "quote_age_s" and value is None:
            row.update(warn=True, line=line)
        out.append(row)
    return out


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
         min_dte: int, today: date | None = None, risk_pct: float = sizing.OPTION_RISK_PCT,
         now: datetime | None = None) -> dict:
    """The option to trade for a read that passed the gate, or none with the reason. Per-contract dollars.
    `liquidity` lists every check run; `liquidity_kills` the failed ones that took a choice off the table;
    `liquidity_warnings` the checks that couldn't run on the long call, and on the short call when the spread
    is the choice."""
    res = _pick(read, chain, spot, stop, account, max_option_pct, min_dte, today, risk_pct, now)
    legs = {"long", "short"} if res.get("choice") == "spread" else {"long"}
    warns = [c for c in res.get("liquidity") or [] if c.get("warn") and c["leg"] in legs]
    if warns:
        res["liquidity_warnings"] = warns
    return res


def _pick(read: dict, chain: dict, spot: float, stop: float, account: float, max_option_pct: float,
          min_dte: int, today: date | None, risk_pct: float, now: datetime | None) -> dict:
    today = today or date.today()
    now = now or datetime.now(timezone.utc)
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
    exp = expiration.isoformat()
    long_checks = liquidity(atm, f"{sym} {exp} {atm['strike']:g}C", "long", MAX_SPREAD_PCT, now)
    out["liquidity"] = list(long_checks)
    kills = [c for c in long_checks if not c["ok"]]
    if kills:
        return {**out, "choice": "none", "liquidity_kills": kills,
                "reason": "thin options: " + "; ".join(c["line"] for c in kills)}

    call = _candidate("call", f"{sym} {exp} {atm['strike']:g}C", [atm], atm["delta"], atm["bid"], atm["ask"],
                      atm["theta"], atm["ask"] - atm["bid"], spot, move, None)
    target = spot * (1 + move / 100)
    above = [c for c in calls if c["strike"] > atm["strike"]]
    spread = None
    short_kills = []
    if above:
        short = min(above, key=lambda c: (abs(c["strike"] - target), c["strike"]))
        short_checks = liquidity(short, f"{sym} {exp} {short['strike']:g}C", "short", MAX_SHORT_SPREAD_PCT, now)
        out["liquidity"] += short_checks
        short_kills = [c for c in short_checks if not c["ok"]]
    if above and not short_kills:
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
        if short_kills:
            reasons.append("thin short leg: " + "; ".join(c["line"] for c in short_kills))
            return {**out, "choice": "none", "liquidity_kills": short_kills, "reason": "; ".join(reasons)}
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


def log(result: dict, rid: str, log_path: Path = LOG, now: datetime | None = None,
        liquidity_path: Path | None = None) -> dict:
    """Append one pick to the options log (without the full candidate list) and return the row. Each liquidity
    kill and warning also goes to the liquidity log as its own row (`kind` skip or warning), with `line` the
    readable one-liner."""
    time = (now or datetime.now()).isoformat(timespec="seconds")
    row = {"id": rid, "date": rid.split("/")[0], "time": time,
           **{k: v for k, v in result.items() if k not in ("candidates", "liquidity")},
           "edges": {k: (c or {}).get("edge") for k, c in (result.get("candidates") or {}).items()}}
    paths.ensure(log_path.parent)
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")
    kills = [("skip", k) for k in result.get("liquidity_kills") or []] + \
            [("warning", w) for w in result.get("liquidity_warnings") or []]
    if kills:
        liquidity_path = liquidity_path or log_path.parent / LIQUIDITY_LOG.name
        paths.ensure(liquidity_path.parent)
        with open(liquidity_path, "a", encoding="utf-8") as f:
            for kind, k in kills:
                f.write(json.dumps({"id": rid, "date": row["date"], "time": time, "symbol": result.get("symbol"),
                                    "kind": kind, "choice": result.get("choice"),
                                    **{x: k[x] for x in ("contract", "leg", "check", "value", "limit", "line")}})
                        + "\n")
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
