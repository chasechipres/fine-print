"""Net dealer gamma on SPY from its option chain (Yahoo, free): which way do market makers hedge tomorrow?

The usual assumption: customers buy puts and sell calls, so dealers are long calls' gamma and short puts'.

    net gamma = sum over strikes of (call gamma x call open interest - put gamma x put open interest) x 100 x spot

Negative: dealers sell as the market falls and buy as it rises, which pushes a move further into the close. Positive:
they lean against it. Only the sign is used, by the gamma book (books.py). Gamma is Black-Scholes from each option's own
implied volatility, over expiries up to MAX_DAYS out (nearly all the gamma is there). An option with no open interest or
an implied volatility under MIN_IV (a dead quote) is left out, and when what's left holds under MIN_COVERAGE of the open
interest, the snapshot is saved as `missing`: no guess.

`fp books gamma` takes one snapshot after the close into private/logs/gamma.jsonl. The gamma book reads the previous
session's, so the sign is always known before the trade.
"""

import json
import math
from datetime import date, datetime, timedelta
from pathlib import Path

from . import paths

LOG = paths.LOGS / "gamma.jsonl"
SYMBOL = "SPY"
MAX_DAYS = 45
MIN_IV = 0.03
MIN_COVERAGE = 0.7


def bs_gamma(spot: float, strike: float, iv: float, years: float) -> float:
    """Black-Scholes gamma per share, rates and dividends ignored."""
    sd = iv * math.sqrt(years)
    d1 = (math.log(spot / strike) + sd * sd / 2) / sd
    return math.exp(-d1 * d1 / 2) / math.sqrt(2 * math.pi) / (spot * sd)


def net_gamma(spot: float, chain: list[dict], day: date) -> dict:
    """{"net_gamma_usd", "sign", ...} for a chain of {"expiry", "type": "call"|"put", "strike", "iv", "oi"} rows, or
    {"missing": why}. Expiries on or before `day` are over."""
    total = oi_all = oi_used = 0.0
    for o in chain:
        left = (date.fromisoformat(o["expiry"]) - day).days
        oi, iv = o.get("oi") or 0, o.get("iv") or 0
        if not 0 < left <= MAX_DAYS or not oi > 0:  # also drops NaN
            continue
        oi_all += oi
        if not iv >= MIN_IV:
            continue
        oi_used += oi
        side = 1 if o["type"] == "call" else -1
        total += side * bs_gamma(spot, o["strike"], iv, left / 365) * oi * 100 * spot
    if not oi_all:
        return {"missing": "no open interest in the chain"}
    coverage = round(oi_used / oi_all, 3)
    if coverage < MIN_COVERAGE:
        return {"missing": f"only {coverage:.0%} of the open interest has a usable implied volatility"}
    return {"spot": round(spot, 2), "net_gamma_usd": round(total), "sign": "negative" if total < 0 else "positive",
            "coverage": coverage}


def yahoo_chain(symbol: str, day: date) -> tuple[float, list[dict]]:
    """(last close, the chain's rows) for every expiry up to MAX_DAYS after `day`."""
    import yfinance as yf

    t = yf.Ticker(symbol)
    spot = float(t.history(period="5d")["Close"].iloc[-1])
    rows = []
    for exp in t.options:
        if not day < date.fromisoformat(exp) <= day + timedelta(days=MAX_DAYS):
            continue
        c = t.option_chain(exp)
        for kind, df in (("call", c.calls), ("put", c.puts)):
            if df is None:  # Yahoo lists the expiry but has no quotes for it
                continue
            rows += [{"expiry": exp, "type": kind, "strike": float(r.strike), "iv": float(r.impliedVolatility),
                      "oi": float(r.openInterest)} for r in df.itertuples()]
    return spot, rows


def load(log: Path = LOG) -> list[dict]:
    """Every snapshot, oldest first."""
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]


def snapshot(now: datetime, fetch=yahoo_chain, log: Path = LOG) -> dict:
    """Measure today's net gamma and log it, once a day. `now` is in ET and has to be past the close. A failed lookup
    is returned as `missing` and not logged, so a later run the same evening can try again."""
    day = now.date()
    if now.strftime("%H:%M") < "16:00":
        raise ValueError("take the gamma snapshot after the 16:00 ET close")
    old = next((r for r in load(log) if r["date"] == day.isoformat()), None)
    if old:
        return {**old, "already_logged": True}
    out = {"date": day.isoformat(), "symbol": SYMBOL, "at": now.isoformat(timespec="seconds")}
    try:
        out.update(net_gamma(*fetch(SYMBOL, day), day))
    except Exception as e:  # Yahoo down or changed
        out["missing"] = f"lookup failed: {type(e).__name__}: {e}"[:200]
    if "missing" not in out:
        paths.ensure(log.parent)
        with log.open("a", encoding="utf-8") as f:
            f.write(json.dumps(out) + "\n")
    return out
