"""Price, technical and fundamental snapshot for a ticker (Yahoo Finance via yfinance)."""

import logging
from datetime import date

import yfinance as yf

from .indicators import atr, dmi, ema, rsi

# yfinance logs HTTP errors (e.g. no fundamentals for ETFs) to stderr; we report gaps in the JSON instead.
logging.getLogger("yfinance").setLevel(logging.CRITICAL)

# Index symbols as Yahoo names them.
YAHOO = {"SPX": "^SPX", "XSP": "^XSP", "NDX": "^NDX", "RUT": "^RUT", "VIX": "^VIX"}

FUNDAMENTALS = (
    "sector", "industry", "marketCap", "trailingPE", "forwardPE", "pegRatio", "priceToSalesTrailing12Months",
    "revenueGrowth", "earningsGrowth", "grossMargins", "operatingMargins", "profitMargins", "freeCashflow",
    "totalCash", "totalDebt", "sharesOutstanding", "shortPercentOfFloat", "beta",
    "recommendationMean", "targetMeanPrice", "numberOfAnalystOpinions",
)


def yahoo_symbol(symbol: str) -> str:
    """The ticker Yahoo Finance uses for `symbol`."""
    return YAHOO.get(symbol.upper(), symbol.upper())


def _pct(a: float, b: float) -> float:
    return round((a / b - 1) * 100, 2)


def technicals(symbol: str) -> dict:
    """A year of daily bars as a snapshot: EMAs and trend, RSI, ATR, ADX, volume against its 20-day average,
    ranges, returns and the last 15 candles."""
    h = yf.Ticker(yahoo_symbol(symbol)).history(period="1y", auto_adjust=True)
    if len(h) < 60:
        raise ValueError(f"not enough price history for {symbol}")
    closes, highs, lows, vols = (h[c].tolist() for c in ("Close", "High", "Low", "Volume"))
    px = closes[-1]
    e20, e50, e200 = ema(closes, 20)[-1], ema(closes, 50)[-1], ema(closes, 200)[-1]
    avg_vol20 = sum(vols[-21:-1]) / 20 or 1
    return {
        "price": round(px, 2),
        "as_of": h.index[-1].isoformat(),
        "ema20": round(e20, 2), "ema50": round(e50, 2), "ema200": round(e200, 2),
        "trend": "up" if px > e20 > e50 else "down" if px < e20 < e50 else "mixed",
        "above_ema200": px > e200,
        "rsi14": round(rsi(closes), 1),
        "atr14": round(atr(highs, lows, closes), 2),
        "atr_pct": round(atr(highs, lows, closes) / px * 100, 2),
        "adx14": round(dmi(highs, lows, closes)["adx"], 1),
        "volume_ratio": round(vols[-1] / avg_vol20, 2),
        "high_20d": round(max(highs[-20:]), 2), "low_20d": round(min(lows[-20:]), 2),
        "high_52w": round(max(highs), 2), "low_52w": round(min(lows), 2),
        "pct_from_52w_high": _pct(px, max(highs)),
        "return_1m_pct": _pct(px, closes[-22]), "return_3m_pct": _pct(px, closes[-64]),
        "recent_candles": [
            {"date": d.date().isoformat(), "o": round(r.Open, 2), "h": round(r.High, 2),
             "l": round(r.Low, 2), "c": round(r.Close, 2), "v": int(r.Volume)}
            for d, r in h.tail(15).iterrows()
        ],
    }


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
    """Yahoo's fundamentals for `symbol` and its next earnings dates, or an error entry when Yahoo has none."""
    t = yf.Ticker(yahoo_symbol(symbol))
    try:
        info = t.info
    except Exception as e:  # Yahoo's quoteSummary endpoint is flaky; technicals still stand alone
        return {"error": f"fundamentals unavailable: {e}"}
    out = {k: info.get(k) for k in FUNDAMENTALS if info.get(k) is not None}
    if not out:
        out["error"] = f"no fundamentals for {symbol} (ETF/index or missing data)"
    try:
        dates = (t.calendar or {}).get("Earnings Date") or []
        out["next_earnings"] = [d.isoformat() for d in dates]
    except Exception:
        pass
    return out


def bars(symbol: str, interval: str) -> list[dict]:
    """The last five days' intraday bars at `interval` ("1m", "5m", ...) from Yahoo (start in ET, high, low,
    close, volume), or [] on failure."""
    try:
        h = yf.Ticker(yahoo_symbol(symbol)).history(period="5d", interval=interval)
    except Exception:
        return []
    return _bar_rows(h)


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


def _bar_rows(h) -> list[dict]:
    from zoneinfo import ZoneInfo

    et = ZoneInfo("America/New_York")
    return [{"start": t.to_pydatetime().astimezone(et), "high": float(r.High), "low": float(r.Low),
             "close": float(r.Close), "volume": float(r.Volume)} for t, r in h.iterrows()]
