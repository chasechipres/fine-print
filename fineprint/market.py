"""Prices, fundamentals and earnings dates (Yahoo Finance via yfinance)."""

import logging
from datetime import date

import yfinance as yf

# yfinance logs HTTP errors (e.g. no fundamentals for ETFs) to stderr; we report gaps in the JSON instead.
logging.getLogger("yfinance").setLevel(logging.CRITICAL)

FUNDAMENTALS = ("sector", "industry", "marketCap", "totalCash", "totalDebt", "freeCashflow", "revenueGrowth",
                "priceToSalesTrailing12Months", "shortPercentOfFloat")


def yahoo_symbol(symbol: str) -> str:
    """The ticker Yahoo Finance uses for `symbol`."""
    return {"VIX": "^VIX"}.get(symbol.upper(), symbol.upper())


def next_earnings(symbol: str, today: date | None = None, strict: bool = False):
    """The next earnings date (a date), or None when Yahoo has none or the lookup fails (strict: that raises instead). Yahoo's calendar keeps a
    report's date through the day it comes out, so a date of today or earlier whose EPS is already reported (a
    before-the-open report) counts as past."""
    try:
        t = yf.Ticker(yahoo_symbol(symbol))
        dates = (t.calendar or {}).get("Earnings Date") or []
        nxt = min(dates) if dates else None
        if nxt is not None and nxt <= (today or date.today()) and nxt in reported_dates(t):
            return None
        return nxt
    except Exception:
        if strict:
            raise
        return None


def reported_dates(ticker) -> set:
    """Dates of reports whose EPS is already out (empty when the lookup fails, so the date is kept)."""
    try:
        df = ticker.get_earnings_dates(limit=4)
        return {ts.date() for ts, eps in df["Reported EPS"].items() if eps == eps}  # NaN != NaN
    except Exception:
        return set()


def fundamentals(symbol: str) -> dict:
    """Yahoo's fundamentals for `symbol`, or an error entry when Yahoo has none."""
    t = yf.Ticker(yahoo_symbol(symbol))
    try:
        info = t.info
    except Exception as e:  # Yahoo's quoteSummary endpoint is flaky
        return {"error": f"fundamentals unavailable: {e}"}
    out = {k: info.get(k) for k in FUNDAMENTALS if info.get(k) is not None}
    if not out:
        out["error"] = f"no fundamentals for {symbol} (ETF/index or missing data)"
    return out


def last(symbol: str):
    """(price, time) of the latest 1-minute bar from Yahoo, or None when it has none."""
    try:
        h = yf.Ticker(yahoo_symbol(symbol)).history(period="1d", interval="1m").dropna(subset=["Close"])
        return (float(h["Close"].iloc[-1]), h.index[-1].to_pydatetime()) if len(h) else None
    except Exception:
        return None


def daily(symbol: str, first: date) -> dict[str, dict]:
    """{YYYY-MM-DD: {"open", "low", "close", "adj", "volume", "split"}} from `first` on, from Yahoo; {} when it has none.
    Prices are adjusted for splits, `adj` (the close) for dividends too; `split` is the ratio on the day of one, else 0."""
    h = yf.Ticker(yahoo_symbol(symbol)).history(start=first.isoformat(), auto_adjust=False)
    if not len(h):
        return {}
    return {d.date().isoformat(): {"open": float(r["Open"]), "low": float(r["Low"]), "close": float(r["Close"]),
                                   "adj": float(r["Adj Close"]), "volume": float(r["Volume"]),
                                   "split": float(r.get("Stock Splits", 0) or 0)}
            for d, r in h.dropna(subset=["Open", "Low", "Close", "Adj Close"]).iterrows()}
