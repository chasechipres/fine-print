"""Strategy books: several strategies side by side, each with its own simulated $10,000, against SPY. Nothing here
places, plans or sizes a real or paper order, and the breakout strategy, its gate and the hook don't read it.

    drift    hold good news for weeks. Buys a stock that gapped up on news the read scores as real, new and not already
             priced in (the inplay-long gate, with materiality MIN_MATERIALITY instead of 4)
    bounce   buy big drops nobody can explain. Buys a stock down MIN_DROP_PCT or more in a day when Claude finds no news
             behind it (`fp books drop --news none`)
    gamma    SPY's last half hour in the direction of the day so far, only when dealer gamma was negative at the previous
             close (dealergamma.py)
    steady   SPY held at TARGET_VOL_PCT volatility: less of it when markets are wild, never more than all in

Each idea gets a control book, traded the same way on what the idea rejects, so the record shows whether the choosing
adds anything: drift_control (the other gappers), bounce_control (drops with news behind them) and gamma_control (days
with positive gamma). Steady's control is SPY itself.

Rules, set before the first day and the same for every book:
    start     every book starts on the first day `fp books run` logs, with START_CASH. No backfill: a replay of old days
              flatters a model that may remember how they ended
    entry     drift, bounce: the first close after the call was saved, 1/SLOTS of the book each, at most MAX_NEW a day
              (best score, then biggest move), never a stock the book already holds
    exit      drift, bounce: the close HOLD sessions later. No stop: the size is the limit on a loss
    gamma     direction is the sign of the move from yesterday's close to 15:30 ET; in at 15:31, out at the close
    steady    weight = TARGET_VOL_PCT / SPY's volatility over VOL_DAYS sessions ending the day before, at most 1
    costs     COST_PCT a side on stocks, SPY_COST_PCT a side on SPY. Idle cash earns nothing
    prices    Yahoo's daily closes, adjusted for splits and dividends, SPY included

`fp books run` logs one row per book per finished session to private/logs/books.jsonl, in order, and never rewrites one;
a missed day is filled in by the next run, since the calls were saved at the time. The row carries the open positions, so
the log is the whole state. `summary` compares the books: the alpha (what's left of the daily return after the part SPY
explains) and its t-stat, with the bar raised for the number of strategies tried, and no verdict before MIN_DAYS.
"""

import json
import math
import statistics
from datetime import date, datetime, timedelta
from pathlib import Path

from . import dealergamma, gate, paths, reads
from .quant import tries_bar

LOG = paths.LOGS / "books.jsonl"
DROPS = paths.LOGS / "drops.jsonl"
STRATEGIES = ("drift", "bounce", "gamma", "steady")
CONTROL = {"drift": "drift_control", "bounce": "bounce_control", "gamma": "gamma_control"}
BOOKS = (*STRATEGIES, *CONTROL.values())
START_CASH = 10_000.0
SLOTS = 20
MAX_NEW = 3
HOLD = 20                  # sessions
STALE_EXIT = 10            # sessions past HOLD to wait for a price before closing at the last one
COST_PCT = 0.25
SPY_COST_PCT = 0.01
MIN_MATERIALITY = 3
MIN_DROP_PCT = 10.0
TARGET_VOL_PCT = 10.0
VOL_DAYS = 20
MIN_DAYS = 60
CLOSE = "16:00"            # ET
SETTLED = "16:05"          # ET: today's daily bar counts as finished from here
NEWS = ("none", "found")


def _load(log: Path) -> list[dict]:
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]


def _append(log: Path, rows: list[dict]) -> None:
    paths.ensure(log.parent)
    with log.open("a", encoding="utf-8") as f:
        f.writelines(json.dumps(r) + "\n" for r in rows)


def load(log: Path = LOG) -> list[dict]:
    """Every logged book day, oldest first."""
    return _load(log)


# ---- the calls each book trades on

def add_drop(symbol: str, move_pct: float, news: str, why: str, now: datetime, sources: list[str] = (),
             log: Path = DROPS) -> dict:
    """Log one big one-day drop and whether news explains it, stamped with the time (ET) so the entry can't come first.
    One call per stock per day, never revised."""
    symbol = symbol.upper()
    if not reads.TICKER_RE.fullmatch(symbol):
        raise ValueError(f"bad symbol {symbol!r}")
    if news not in NEWS:
        raise ValueError(f"news is one of {', '.join(NEWS)}")
    if not move_pct <= -MIN_DROP_PCT:
        raise ValueError(f"a drop is {-MIN_DROP_PCT:g}% or worse (got {move_pct:+g}%)")
    if not why.strip():
        raise ValueError("say what was found, or where you looked")
    if news == "found" and not list(sources):
        raise ValueError("news found needs a --source")
    day = now.date().isoformat()
    if any(r["symbol"] == symbol and r["date"] == day for r in _load(log)):
        raise ValueError(f"{symbol} already has a call today")
    row = {"date": day, "at": now.isoformat(timespec="seconds"), "symbol": symbol, "move_pct": move_pct, "news": news,
           "why": why.strip(), "sources": list(sources)}
    _append(log, [row])
    return row


def is_drift(read: dict) -> bool:
    """Whether a read is a drift buy: every inplay-long check but materiality, which needs MIN_MATERIALITY."""
    failed = {c["check"] for c in gate.evaluate(read) if not c["ok"]}
    return failed <= {"materiality"} and read["materiality"] >= MIN_MATERIALITY


def read_calls(day: str, day_reads: list[dict]) -> dict[str, list[dict]]:
    """Drift's calls and its control's for one day's reads: every stock that gapped up, split by is_drift. A read saved
    after its day is left out (it could know the result)."""
    out = {"drift": [], "drift_control": []}
    for r in day_reads:
        gap = r.get("gap_pct")
        if gap is None or gap < gate.min_gap(r) or r["saved"][:10] > day:
            continue
        out["drift" if is_drift(r) else "drift_control"].append(
            {"symbol": r["ticker"], "id": r["id"], "score": r["materiality"], "move": gap})
    return out


def drop_calls(prev: str, day: str, drops: list[dict]) -> dict[str, list[dict]]:
    """Bounce's calls and its control's to buy at `day`'s close: saved after the close of `prev`, the session before,
    and before `day`'s."""
    out = {"bounce": [], "bounce_control": []}
    for r in drops:
        if f"{prev}T{CLOSE}" <= r["at"][:16] < f"{day}T{CLOSE}":
            out["bounce" if r["news"] == "none" else "bounce_control"].append(
                {"symbol": r["symbol"], "id": f"{r['date']}/{r['symbol']}", "score": 0, "move": -r["move_pct"]})
    return out


# ---- one session of one book. closes: {"SPY": {iso day: adjusted close}, ...}

def hold_day(prev: dict | None, day: str, calls: list[dict], closes: dict) -> dict:
    """drift, bounce and their controls: mark, close what's done, then buy today's calls at the close."""
    before = prev["equity"] if prev else START_CASH
    cash = prev["cash"] if prev else START_CASH
    spy, side = closes["SPY"], COST_PCT / 100
    held, closed, stale = [], [], []
    for p in prev["positions"] if prev else []:
        p = {**p, "days": p["days"] + 1}
        px = closes.get(p["symbol"], {})
        if day in px and p["last"] in px:
            p.update(value=p["value"] * px[day] / px[p["last"]], last=day)
        else:
            stale.append(p["symbol"])
        done = p["days"] >= HOLD and (p["last"] == day or p["days"] >= HOLD + STALE_EXIT)
        if not done:
            held.append(p)
            continue
        got = p["value"] * (1 - side)
        cash += got
        pct = (got / p["cost"] - 1) * 100
        closed.append({"symbol": p["symbol"], "id": p["id"], "entry": p["entry"], "days": p["days"],
                       "pct": round(pct, 2), "vs_spy_pct": round(pct - (spy[day] / spy[p["entry"]] - 1) * 100, 2),
                       **({"stale_since": p["last"]} if p["last"] != day else {})})
    equity = cash + sum(p["value"] for p in held)
    opened, skipped = [], {}
    for c in sorted(calls, key=lambda c: (-c["score"], -c["move"], c["symbol"])):
        size = min(equity / SLOTS, cash)
        why = ("held" if any(p["symbol"] == c["symbol"] for p in held) else
               "no_price" if day not in closes.get(c["symbol"], {}) else
               "day_full" if len(opened) >= MAX_NEW else
               "book_full" if len(held) >= SLOTS or size <= 0 else None)
        if why:
            skipped.setdefault(why, []).append(c["symbol"])
            continue
        cash -= size
        held.append({"symbol": c["symbol"], "id": c["id"], "entry": day, "last": day, "days": 0, "cost": size,
                     "value": size * (1 - side)})
        opened.append(c["symbol"])
    invested = sum(p["value"] for p in held)
    equity = cash + invested
    return {"equity": equity, "ret": equity / before - 1, "exposure": round(invested / equity, 4), "cash": cash,
            "positions": held, "opened": opened, "closed": closed, "skipped": skipped, "no_price": stale}


def last_half_hour(bars: list[dict], day_ret: float) -> dict | None:
    """The gamma book's trade on one session's 1-minute SPY bars, before costs: direction of the move to 15:30, in at
    15:31 (the 15:30 bar's close), out at the last bar. None when the bars don't reach the close."""
    at = {b["start"].strftime("%H:%M"): b["close"] for b in bars}
    end = max((t for t in at if t < CLOSE), default="")
    if end < "15:55" or not {"15:29", "15:30"} <= set(at):
        return None
    so_far = (1 + day_ret) * at["15:29"] / at[end] - 1
    side = (so_far > 0) - (so_far < 0)
    return {"side": side, "day_so_far_pct": round(so_far * 100, 3), "entry": at["15:30"], "exit": at[end],
            "pct": side * (at[end] / at["15:30"] - 1) * 100}


def gamma_day(prev: dict | None, sign: str | None, wants: str, trade: dict | None) -> dict:
    """The gamma book (wants negative) or its control (wants positive) for one session."""
    before = prev["equity"] if prev else START_CASH
    out = {"gamma": sign, "closed": []}
    ret = 0.0
    if prev is None:
        out["note"] = "first day"
    elif sign is None:
        out["note"] = "no gamma snapshot from the session before"
    elif sign != wants:
        pass
    elif trade is None:
        out["note"] = "no full session of minute bars (an early close, or the feed was down)"
    elif trade["side"]:
        ret = trade["pct"] / 100 - 2 * SPY_COST_PCT / 100
        out["closed"] = [{"symbol": "SPY", **trade, "pct": round(ret * 100, 4), "vs_spy_pct": round(ret * 100, 4)}]
    return {"equity": before * (1 + ret), "ret": ret, "exposure": 0.0, **out}


def steady_weight(spy: dict[str, float], day: str) -> float | None:
    """The share of the book in SPY after `day`'s close, from the VOL_DAYS returns ending the session before."""
    days = sorted(d for d in spy if d < day)[-(VOL_DAYS + 1):]
    if len(days) < VOL_DAYS + 1:
        return None
    vol = statistics.stdev(spy[b] / spy[a] - 1 for a, b in zip(days, days[1:])) * math.sqrt(252) * 100
    return min(1.0, TARGET_VOL_PCT / vol) if vol else 1.0


def steady_day(prev: dict | None, day: str, spy_ret: float, spy: dict[str, float]) -> dict:
    """The steady book for one session: yesterday's weight earns SPY's return, then it resets at the close."""
    before, w = (prev["equity"], prev["exposure"]) if prev else (START_CASH, 0.0)
    gross = w * spy_ret
    drifted = w * (1 + spy_ret) / (1 + gross)
    target = steady_weight(spy, day)
    target = drifted if target is None else target
    ret = (1 + gross) * (1 - abs(target - drifted) * SPY_COST_PCT / 100) - 1
    return {"equity": before * (1 + ret), "ret": ret, "exposure": round(target, 4), "closed": []}


# ---- the run

def _finished(day: str, now: datetime) -> bool:
    return day < now.date().isoformat() or (day == now.date().isoformat() and now.strftime("%H:%M") >= SETTLED)


def run(now: datetime, through: str | None = None, daily=None, minutes=None, log: Path = LOG, drops: Path = DROPS,
        gamma: Path = dealergamma.LOG, root: Path | None = None) -> dict:
    """Log every finished session since the last logged one, up to `through` (default today). The first run logs only
    the latest finished session: that's day one. now: ET. daily(symbol, first) -> {iso day: adjusted close};
    minutes(symbol, day) -> 1-minute bars; both from market by default."""
    from . import market

    daily, minutes = daily or market.daily_closes, minutes or market.full_day_bars
    through = min(through or now.date().isoformat(), now.date().isoformat())
    rows = load(log)
    last = {r["book"]: r for r in rows}
    done = rows[-1]["date"] if rows else ""
    first = date.fromisoformat(done or through) - timedelta(days=90)
    try:
        spy = daily("SPY", first)
    except Exception as e:  # feed down: a later run fills the day in
        return {"logged": [], "note": f"no SPY prices ({type(e).__name__}); try again later"}
    sessions = [d for d in sorted(spy) if d <= through and _finished(d, now)]
    todo = [d for d in sessions if d > done] if done else sessions[-1:]
    if not todo:
        return {"logged": [], "note": "no finished session to log" if spy else "no SPY prices; try again later"}
    all_drops = _load(drops)
    signs = {r["date"]: r["sign"] for r in dealergamma.load(gamma)}
    by_day: dict[str, list[dict]] = {}
    for r in reads.all_reads(root, since=todo[0]):
        by_day.setdefault(r["id"].partition("/")[0], []).append(r)
    calls, waiting = {}, None
    for day in todo:
        prev = max(d for d in spy if d < day)  # 90 days of SPY sit before the first one
        calls[day] = {**read_calls(day, by_day.get(day, [])), **drop_calls(prev, day, all_drops)}
    symbols = {c["symbol"] for by in calls.values() for cs in by.values() for c in cs}
    symbols |= {p["symbol"] for r in last.values() for p in r.get("positions", [])}
    closes, failed = {"SPY": spy}, []
    for s in sorted(symbols - {"SPY"}):
        try:
            closes[s] = daily(s, first)
        except Exception:  # one bad symbol: its positions keep their last value, its call is skipped as no_price
            failed.append(s)
    logged = []
    for day in todo:
        prev_day = max(d for d in spy if d < day)
        spy_ret, sign = spy[day] / spy[prev_day] - 1, signs.get(prev_day)
        trade = None
        if last and sign:
            trade = last_half_hour(minutes("SPY", date.fromisoformat(day)), spy_ret)
            if trade is None and day == now.date().isoformat():
                waiting = f"{day}: SPY's last minutes aren't out yet; the next run logs it"
                break
        new = {b: hold_day(last.get(b), day, calls[day][b], closes)
               for b in ("drift", "bounce", "drift_control", "bounce_control")}
        new["gamma"] = gamma_day(last.get("gamma"), sign, "negative", trade)
        new["gamma_control"] = gamma_day(last.get("gamma_control"), sign, "positive", trade)
        new["steady"] = steady_day(last.get("steady"), day, spy_ret, spy)
        day_rows = [{"date": day, "book": b, "spy_ret": spy_ret if last else 0.0, **new[b]} for b in BOOKS]
        _append(log, day_rows)
        last = {r["book"]: r for r in day_rows}
        logged.append({"date": day, "books": {b: {
            "equity": round(new[b]["equity"], 2), "day_pct": round(new[b]["ret"] * 100, 2),
            **{k: new[b][k] for k in ("opened", "closed", "skipped", "no_price", "note") if new[b].get(k)}}
            for b in BOOKS}})
    out = {"logged": logged}
    if waiting:
        out["waiting"] = waiting
    if failed:
        out["price_lookup_failed"] = failed
    return out


# ---- the comparison

def alpha(rets: list[float], spy: list[float]) -> dict:
    """The regression of a book's daily returns on SPY's: beta, the alpha in % a year and its t-stat."""
    n = len(rets)
    if n < 3:
        return {"beta": None, "alpha_year_pct": None, "alpha_t": None}
    mx, my = sum(spy) / n, sum(rets) / n
    sxx = sum((x - mx) ** 2 for x in spy)
    beta = sum((x - mx) * (y - my) for x, y in zip(spy, rets)) / sxx if sxx else 0.0
    a = my - beta * mx
    s2 = sum((y - a - beta * x) ** 2 for x, y in zip(spy, rets)) / (n - 2)
    se = math.sqrt(s2 * (1 / n + (mx * mx / sxx if sxx else 0.0)))
    return {"beta": round(beta, 2), "alpha_year_pct": round(a * 252 * 100, 1),
            "alpha_t": round(a / se, 2) if se > 1e-12 else None}


def _curve(rets: list[float]) -> dict:
    eq = peak = 1.0
    worst = 0.0
    for r in rets:
        eq *= 1 + r
        peak = max(peak, eq)
        worst = min(worst, eq / peak - 1)
    sd = statistics.stdev(rets) if len(rets) > 1 else 0.0
    return {"total_pct": round((eq - 1) * 100, 2), "max_drawdown_pct": round(worst * 100, 2),
            "sharpe": round(sum(rets) / len(rets) / sd * math.sqrt(252), 2) if sd > 1e-12 else None}


def _trades(closed: list[dict]) -> dict:
    n = len(closed)
    if not n:
        return {"trades": 0}
    return {"trades": n, "win_rate": round(sum(c["pct"] > 0 for c in closed) / n, 3),
            "avg_pct": round(sum(c["pct"] for c in closed) / n, 3),
            "avg_vs_spy_pct": round(sum(c["vs_spy_pct"] for c in closed) / n, 3)}


def summary(rows: list[dict]) -> dict:
    """The books side by side, with SPY over the same days, each strategy against its control, and a verdict."""
    if not rows:
        return {"days": 0, "note": "no days logged yet: `fp books run` after a close"}
    by: dict[str, list[dict]] = {}
    for r in rows:
        by.setdefault(r["book"], []).append(r)
    spy = [r["spy_ret"] for r in by["steady"]]
    bar = tries_bar(len(STRATEGIES))
    books = {}
    for b in BOOKS:
        rs = [r["ret"] for r in by[b]]
        books[b] = {"equity": round(by[b][-1]["equity"], 2), **_curve(rs), **alpha(rs, spy),
                    **_trades([c for r in by[b] for c in r["closed"]]),
                    "open": len(by[b][-1].get("positions", []))}
    n = len(spy)
    for b in STRATEGIES:
        t = books[b]["alpha_t"]
        books[b]["verdict"] = (f"too early ({n} of {MIN_DAYS} days)" if n < MIN_DAYS else
                               "no result yet" if t is None else "beats SPY by more than luck" if t > bar else
                               "behind SPY" if t < 0 else "ahead, but could be luck")
    vs = {}
    for b, c in CONTROL.items():
        a, k = books[b].get("avg_vs_spy_pct"), books[c].get("avg_vs_spy_pct")
        vs[b] = {"trades": books[b]["trades"], "control_trades": books[c]["trades"],
                 "edge_pct_a_trade": round(a - k, 3) if a is not None and k is not None else None}
    return {"since": rows[0]["date"], "through": rows[-1]["date"], "days": n, "t_bar": round(bar, 2),
            "spy": _curve(spy), "books": books, "picks_vs_control": vs}


def counts(rows: list[dict]) -> dict[str, int]:
    """Days logged per strategy (controls left out), for `fp quant`'s count of ideas tried."""
    return {f"{b} book": sum(r["book"] == b for r in rows) for b in STRATEGIES}
