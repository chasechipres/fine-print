"""Price, technical and fundamental snapshot for a ticker (Yahoo Finance via yfinance)."""

import logging
from datetime import date

import yfinance as yf

from .indicators import atr, dmi, ema, rsi

# yfinance logs HTTP errors (e.g. no fundamentals for ETFs) to stderr; we report gaps in the JSON instead.
logging.getLogger("yfinance").setLevel(logging.CRITICAL)

ALPACA_BARS_URL = "https://data.alpaca.markets/v2/stocks/{symbol}/bars"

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


TREND_PERIOD = 14


def trend(symbol: str, before: date, history=None) -> dict:
    """ATR and ADX (14-day, Wilder) from the daily bars of the sessions before `before` (a read's day), for logging
    on the read: measurement only, nothing trades on it. A read saved the evening before its day uses that day's
    finished session; a pre-market read uses yesterday's. Never raises: when Yahoo has no bars, too few, or the
    lookup fails, it returns {"missing": why} instead, and the read saves as usual. history(symbol) -> a DataFrame
    of daily bars (default Yahoo's, a year, adjusted), for tests."""
    out = {"source": "yahoo", "period": TREND_PERIOD}
    try:
        h = (history or _daily_history)(symbol)
        h = h[[d.date() < before for d in h.index]].dropna(subset=["High", "Low", "Close"])
        if len(h) < 2 * TREND_PERIOD + 1:
            return {**out, "missing": f"{len(h)} daily bars before {before.isoformat()}; needs {2 * TREND_PERIOD + 1}"}
        highs, lows, closes = (h[c].tolist() for c in ("High", "Low", "Close"))
        a, d = atr(highs, lows, closes, TREND_PERIOD), dmi(highs, lows, closes, TREND_PERIOD)
        return {**out, "as_of": h.index[-1].date().isoformat(), "close": round(closes[-1], 2),
                "atr14": round(a, 2), "atr_pct": round(a / closes[-1] * 100, 2) if closes[-1] else None,
                "adx14": round(d["adx"], 1), "plus_di14": round(d["plus_di"], 1), "minus_di14": round(d["minus_di"], 1)}
    except Exception as e:  # a lookup failure is logged on the read, never a reason to refuse it
        return {**out, "missing": f"lookup failed: {type(e).__name__}: {e}"[:200]}


def _daily_history(symbol: str):
    return yf.Ticker(yahoo_symbol(symbol)).history(period="1y", auto_adjust=True)


def dollar_volume(symbol: str, days: int = 20) -> float | None:
    """Average daily dollar volume (close x volume) over the last `days` sessions, or None."""
    try:
        h = yf.Ticker(yahoo_symbol(symbol)).history(period="2mo").tail(days)
        return float((h["Close"] * h["Volume"]).mean()) if len(h) else None
    except Exception:
        return None


def next_earnings(symbol: str, today: date | None = None):
    """The next earnings date (a date), or None when Yahoo has none or the lookup fails. Yahoo's calendar keeps a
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


def day_bars(symbol: str, day: date) -> list[dict]:
    """One regular session's 1-minute bars, in the same shape as bars(): from Alpaca's consolidated feed when its
    keys are set (years of history), else from Yahoo (about the last 30 days). [] when neither has the day."""
    try:
        rows = alpaca_day_bars(symbol, day)
        if rows:
            return rows
    except Exception:
        pass
    return yahoo_day_bars(symbol, day)


ALPACA_DELAY_MIN = 16  # the free plan refuses SIP bars from the latest 15 minutes; ask for nothing newer


def alpaca_day_bars(symbol: str, day: date, get=None, now=None) -> list[dict]:
    """One regular session's 1-minute bars from Alpaca's consolidated (SIP) feed, the same free keys as the news.
    The free plan serves years of history but not the latest 15 minutes, so a session still running ends that far
    back. ValueError without the keys."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    et = ZoneInfo("America/New_York")
    start, end = (datetime(day.year, day.month, day.day, h, m, tzinfo=et) for h, m in ((9, 30), (16, 0)))
    return _alpaca(symbol, start, end, "1Min", get, now)


def alpaca_bars(symbol: str, first: date, last: date, until, get=None, now=None) -> list[dict]:
    """5-minute bars in every session Alpaca's feed carries (pre-market, after-hours and, when the feed has them,
    overnight), from `first` at 00:00 ET to `last` at `until` (a time, ET). ValueError without the keys."""
    from datetime import datetime, time
    from zoneinfo import ZoneInfo

    et = ZoneInfo("America/New_York")
    return _alpaca(symbol, datetime.combine(first, time(0, 0), tzinfo=et), datetime.combine(last, until, tzinfo=et),
                   "5Min", get, now)


def _alpaca(symbol: str, start, end, timeframe: str, get=None, now=None) -> list[dict]:
    import json
    import os
    import urllib.parse
    from datetime import datetime, timedelta

    from . import news

    news.load_env()
    key, secret = os.environ.get("ALPACA_API_KEY_ID"), os.environ.get("ALPACA_API_SECRET_KEY")
    if not key or not secret:
        raise ValueError("set ALPACA_API_KEY_ID and ALPACA_API_SECRET_KEY for Alpaca bars")
    et = start.tzinfo
    end = min(end, (now or datetime.now(et)) - timedelta(minutes=ALPACA_DELAY_MIN))
    if end <= start:
        return []
    q = urllib.parse.urlencode({"timeframe": timeframe, "start": start.isoformat(), "end": end.isoformat(),
                                "feed": "sip", "adjustment": "raw", "limit": 10000})
    url = ALPACA_BARS_URL.format(symbol=urllib.parse.quote(symbol.upper())) + "?" + q
    data = json.loads((get or news._get)(url, {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}))
    return [{"start": datetime.fromisoformat(b["t"].replace("Z", "+00:00")).astimezone(et), "open": float(b["o"]),
             "high": float(b["h"]), "low": float(b["l"]), "close": float(b["c"]), "volume": float(b["v"])}
            for b in data.get("bars") or []]


def yahoo_day_bars(symbol: str, day: date) -> list[dict]:
    """One regular session's 1-minute bars from Yahoo, which keeps them for about the last 30 days; older days
    (or a failed lookup) come back []."""
    from datetime import timedelta

    try:
        h = yf.Ticker(yahoo_symbol(symbol)).history(start=day.isoformat(), end=(day + timedelta(days=1)).isoformat(),
                                                    interval="1m", prepost=False)
    except Exception:
        return []
    return _bar_rows(h)


def full_day_bars(symbol: str, day: date) -> list[dict]:
    """day_bars, but through the close: Alpaca's free feed runs 16 minutes behind, so right after the close its day is
    cut short and Yahoo's is used instead when it goes further."""
    rows = day_bars(symbol, day)
    if rows and max(b["start"].strftime("%H:%M") for b in rows) >= "15:59":
        return rows
    return max(rows, yahoo_day_bars(symbol, day), key=len)


def daily_closes(symbol: str, first: date) -> dict[str, float]:
    """{YYYY-MM-DD: close adjusted for splits and dividends} from `first` on, from Yahoo; {} when it has none."""
    h = yf.Ticker(yahoo_symbol(symbol)).history(start=first.isoformat(), auto_adjust=True)
    return {d.date().isoformat(): float(c) for d, c in h["Close"].dropna().items()} if len(h) else {}


def daily_prices(symbol: str, first: date) -> dict[str, dict]:
    """{YYYY-MM-DD: {"open", "close"}}, adjusted for splits and dividends, from `first` on, from Yahoo; {} when it has
    none."""
    h = yf.Ticker(yahoo_symbol(symbol)).history(start=first.isoformat(), auto_adjust=True)
    if not len(h):
        return {}
    return {d.date().isoformat(): {"open": float(r.Open), "close": float(r.Close)}
            for d, r in h.dropna(subset=["Open", "Close"]).iterrows()}


def yahoo_prepost_bars(symbol: str, first: date, last: date) -> list[dict]:
    """5-minute bars with the pre-market and after-hours (no overnight session) from `first` through `last`, from
    Yahoo (about the last 60 days); [] on failure."""
    from datetime import timedelta

    try:
        h = yf.Ticker(yahoo_symbol(symbol)).history(start=first.isoformat(), end=(last + timedelta(days=1)).isoformat(),
                                                    interval="5m", prepost=True)
    except Exception:
        return []
    return _bar_rows(h)


def _bar_rows(h) -> list[dict]:
    from zoneinfo import ZoneInfo

    et = ZoneInfo("America/New_York")
    return [{"start": t.to_pydatetime().astimezone(et), "high": float(r.High), "low": float(r.Low),
             "close": float(r.Close), "volume": float(r.Volume)} for t, r in h.iterrows()]
