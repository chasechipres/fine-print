"""Past prices and news for the bounce replay (replay.py), from free sources. Downloads only: no result is worked out here,
and nothing is written outside the data folder (replay-data/, git-ignored).

    tickers   Alpaca's asset list, inactive ones included, so most stocks that later failed or were bought are in it. For a
              bankrupt ticker (five letters ending in Q) the one it traded under before is tried too. A --listing CSV
              with a `symbol` column adds tickers Alpaca leaves out
    prices    Alpaca's daily bars (SIP, from 2016): raw for the price and volume screen, adjusted for splits, dividends
              and spin-offs for returns. A listed ticker's bars include its old names; a gone ticker's are the ones that
              printed under it
    drops     every one-day fall of books.MIN_DROP_PCT or more that passes the live scan's price and volume filters.
              Free data has no past market caps, so MIN_DOLLAR_VOLUME stands in for the $300M floor
    news      for the PER_DAY biggest drops a day (the live cycle checks that many): Alpaca's headlines from the last 48
              hours, or since the close before if that's longer, up to CHECKED_AT; and EDGAR's quarterly filing index

Every step is saved as it finishes and picked up where it stopped. Requests stay at half of Alpaca's free limit, and nothing
is fetched on a weekday between QUIET hours (ET), when the bot trades with the same keys.
"""

import csv
import gzip
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from . import books, leveraged, news, paths

DATA = paths.ROOT / "replay-data"
ET = ZoneInfo("America/New_York")
FIRST, LAST = "2016-01-04", "2026-12-24"  # the bars asked for: Alpaca's first day, and a fixed last one
ASSETS_URLS = ("https://paper-api.alpaca.markets/v2/assets", "https://api.alpaca.markets/v2/assets")  # paper or live keys
BARS_URL = "https://data.alpaca.markets/v2/stocks/bars"
INDEX_URL = "https://www.sec.gov/Archives/edgar/full-index/{year}/QTR{q}/master.gz"
MIN_PRICE, MIN_VOLUME, VOLUME_DAYS = 5.0, 500_000, 30  # the live scan's filters
MIN_DOLLAR_VOLUME = 5_000_000  # a day, over the same VOLUME_DAYS
PER_DAY = 8
WINDOW_DAYS = 60  # calendar days of closes kept after a drop: the hold, plus the wait for a stock that stops trading
KNOWN_DAYS = 90   # no headline at all in this long: the news source doesn't cover the stock (or it had another ticker)
CHECKED_AT = "16:20"  # ET, when the live cycle looks for news
# Filings that can explain a drop. Not insider trades (4) or holdings (13D/G), which the live check lists too
FORMS = {"8-K", "8-K/A", "6-K", "6-K/A", "10-Q", "10-K", "10-K/A", "10-Q/A", "20-F", "NT 10-Q", "NT 10-K", "S-1", "S-3",
         "424B3", "424B4", "424B5"}
PER_MINUTE = 100
QUIET = ("08:30", "17:30")
MONTH_SYMBOLS, DAY_SYMBOLS = 200, 40
FUND = re.compile(r"\b(ETFs?|ETNs?|funds?|ProShares|Direxion|iShares|SPDR|VelocityShares|GraniteShares|iPath|PowerShares|"
                  r"MicroSectors|REX Shares|T-REX|Tradr|YieldMax|Vanguard|Grayscale|index|[1-4]X)\b", re.I)
NOT_COMMON = re.compile(r"\b(warrants?|rights|units?|preferred|notes due|debentures?)\b", re.I)


class Quiet(RuntimeError):
    """The bot's hours: stop, and go on from here at the next run."""


# ---- requests

_last = 0.0


def fetch(url: str, headers: dict, tries: int = 6) -> bytes:
    """One polite GET: paced, compressed, retried when the server is busy, refused in the bot's hours."""
    global _last
    now = datetime.now(ET)
    if now.weekday() < 5 and QUIET[0] <= now.strftime("%H:%M") < QUIET[1]:
        raise Quiet(f"weekday {QUIET[0]}-{QUIET[1]} ET is the bot's: run the same command later, it goes on from here")
    for n in range(tries):
        time.sleep(max(0.0, _last + 60 / PER_MINUTE - time.monotonic()))
        _last = time.monotonic()
        try:
            req = urllib.request.Request(url, headers={**headers, "Accept-Encoding": "gzip"})
            with urllib.request.urlopen(req, timeout=60) as r:
                raw = r.read()
                return gzip.decompress(raw) if r.headers.get("Content-Encoding") == "gzip" else raw
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504) or n == tries - 1:
                raise
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if n == tries - 1:
                raise
        time.sleep(5 * 2 ** n)
    raise AssertionError("unreachable")


def _keys() -> dict:
    news.load_env()
    key, secret = os.environ.get("ALPACA_API_KEY_ID"), os.environ.get("ALPACA_API_SECRET_KEY")
    if not key or not secret:
        raise ValueError("set ALPACA_API_KEY_ID and ALPACA_API_SECRET_KEY (the keys `fp news` uses)")
    return {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}


def _pages(get, url: str, params: dict):
    """Every page of an Alpaca answer."""
    token = None
    while True:
        q = {**params, **({"page_token": token} if token else {})}
        data = json.loads(get(f"{url}?{urllib.parse.urlencode(q)}", _keys()))
        yield data
        token = data.get("next_page_token")
        if not token:
            return


def _bars(get, symbols: list[str], timeframe: str, start: str, end: str, adjustment: str, listed: bool) -> dict:
    """{ticker: its bars}. One ticker Alpaca calls invalid refuses the whole request, so the batch is halved around it."""
    out: dict[str, list[dict]] = {}
    params = {"symbols": ",".join(symbols), "timeframe": timeframe, "start": start, "end": f"{end}T23:59:59Z",
              "limit": 10000, "adjustment": adjustment, "feed": "sip", **({} if listed else {"asof": "-"})}
    try:
        for page in _pages(get, BARS_URL, params):
            for s, bars in (page.get("bars") or {}).items():
                out.setdefault(s, []).extend(bars)
    except urllib.error.HTTPError as e:
        if e.code != 400 or b"invalid symbol" not in e.read().lower():
            raise
        if len(symbols) == 1:
            return {}
        half = len(symbols) // 2
        return {k: v for part in (symbols[:half], symbols[half:])
                for k, v in _bars(get, part, timeframe, start, end, adjustment, listed).items()}
    return out


def _day(bar: dict) -> str:
    """A daily bar's session (its time is midnight ET, in UTC)."""
    return datetime.fromisoformat(bar["t"].replace("Z", "+00:00")).astimezone(ET).date().isoformat()


def _save(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj), encoding="utf-8")
    tmp.replace(path)


def _load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _say(msg: str) -> None:
    print(f"{datetime.now(ET):%H:%M} {msg}", file=sys.stderr, flush=True)


# ---- 1. which tickers

def universe(assets: list[dict], extra: list[dict] = ()) -> dict[str, dict]:
    """{ticker: {"name", "listed"}}: common stock, listed now or gone. Funds, warrants, units and preferreds are out (the
    live scan drops them for having no market cap)."""
    ok = re.compile(r"[A-Z]{1,5}(\.[AB])?").fullmatch
    out: dict[str, dict] = {}
    rows = [(a["symbol"], a.get("name") or "", a.get("status") == "active", a.get("exchange") or "") for a in assets]
    rows += [(r["symbol"], r.get("name") or "", False, r.get("assetType") or "") for r in extra]
    for sym, name, listed, where in sorted(rows, key=lambda r: not r[2]):  # listed first: it wins a reused ticker
        if where == "ETF" or (listed and where == "OTC") or FUND.search(name) or NOT_COMMON.search(name):
            continue
        names = [sym] + ([sym[:-1]] if len(sym) == 5 and sym.endswith("Q") else [])
        for s in names:
            if ok(s) and s not in out and not leveraged.is_fund(s):
                out[s] = {"name": name, "listed": listed}
    return out


def get_universe(get, data: Path, listing: Path | None) -> dict[str, dict]:
    path = data / "tickers.json"
    if path.exists():
        if listing:
            raise ValueError(f"the ticker list in {data} is already made; start a new folder with --data to add a listing")
        return _load(path)
    assets, error = [], None
    for url in ASSETS_URLS:
        try:
            assets = [a for status in ("active", "inactive")
                      for a in json.loads(get(f"{url}?status={status}&asset_class=us_equity", _keys()))]
            break
        except urllib.error.HTTPError as e:
            if e.code not in (401, 403):
                raise
            error = e
    if not assets:
        raise ValueError(f"Alpaca refused the keys for its asset list ({error})")
    extra = []
    if listing:
        with listing.open(encoding="utf-8", newline="") as f:
            extra = list(csv.DictReader(f))
    out = universe(assets, extra)
    _save(path, out)
    return out


# ---- 2. which of them traded enough, and when

def liquid_months(bars: list[dict]) -> list[str] | None:
    """The first and last month a stock could have passed the screen: VOLUME_DAYS sessions touch at most three months, so
    one of them has to hold a third of the volume."""
    ok = [_day(b)[:7] for b in bars if b["h"] > MIN_PRICE and b["v"] >= MIN_VOLUME * VOLUME_DAYS / 3]
    return [min(ok), max(ok)] if ok else None


def get_liquid(get, data: Path, tickers: dict) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for listed in (True, False):
        syms = sorted(s for s, t in tickers.items() if t["listed"] == listed)
        for i in range(0, len(syms), MONTH_SYMBOLS):
            path = data / "months" / f"{'listed' if listed else 'gone'}-{i // MONTH_SYMBOLS:04d}.json"
            if not path.exists():
                got = _bars(get, syms[i:i + MONTH_SYMBOLS], "1Month", FIRST, LAST, "raw", listed)
                _save(path, {s: m for s, b in got.items() if (m := liquid_months(b))})
                _say(f"monthly volume: {i + len(syms[i:i + MONTH_SYMBOLS])} of {len(syms)} "
                     f"{'listed' if listed else 'gone'} tickers")
            out.update(_load(path))
    return out


# ---- 3. the drops

def drops(symbol: str, raw: list[dict], adjusted: list[dict]) -> list[dict]:
    """Every session a stock fell books.MIN_DROP_PCT or more and passed the screen, with its adjusted closes from that day
    through WINDOW_DAYS later."""
    adj = {_day(b): b["c"] for b in adjusted}
    raw = [(d, b["c"], b["v"]) for b in raw if (d := _day(b)) in adj]
    out = []
    for i in range(VOLUME_DAYS - 1, len(raw)):
        day, close, _ = raw[i]
        move = (adj[day] / adj[raw[i - 1][0]] - 1) * 100
        if move > -books.MIN_DROP_PCT or close <= MIN_PRICE:
            continue
        span = raw[i - VOLUME_DAYS + 1:i + 1]
        if sum(v for _, _, v in span) / VOLUME_DAYS <= MIN_VOLUME or \
                sum(c * v for _, c, v in span) / VOLUME_DAYS < MIN_DOLLAR_VOLUME:
            continue
        until = (date.fromisoformat(day) + timedelta(days=WINDOW_DAYS)).isoformat()
        out.append({"id": f"{day}/{symbol}", "symbol": symbol, "date": day, "prev": raw[i - 1][0],
                    "move_pct": round(move, 2), "close": close, "volume": raw[i][2],
                    "closes": {d: adj[d] for d, _, _ in raw[i:] if d <= until}})
    return out


def get_drops(get, data: Path, tickers: dict, liquid: dict[str, list[str]]) -> list[dict]:
    """Every drop in the data, oldest first, biggest first within a day."""
    out = []
    for listed in (True, False):
        syms = sorted((s for s in liquid if tickers[s]["listed"] == listed), key=lambda s: (liquid[s], s))
        for i in range(0, len(syms), DAY_SYMBOLS):
            path = data / "drops" / f"{'listed' if listed else 'gone'}-{i // DAY_SYMBOLS:04d}.json"
            if not path.exists():
                batch = syms[i:i + DAY_SYMBOLS]
                first = date.fromisoformat(min(liquid[s][0] for s in batch) + "-01") - timedelta(days=100)
                last = date.fromisoformat(max(liquid[s][1] for s in batch) + "-01") + timedelta(days=100)
                span = max(first.isoformat(), FIRST), min(last.isoformat(), LAST)
                raw, adj = (_bars(get, batch, "1Day", *span, a, listed) for a in ("raw", "all"))
                _save(path, [e for s in batch if s in raw for e in drops(s, raw[s], adj.get(s, []))])
                _say(f"daily prices: {i + len(batch)} of {len(syms)} {'listed' if listed else 'gone'} tickers")
            out += [{**e, "listed": listed, "name": tickers[e["symbol"]]["name"]} for e in _load(path)]
    return dedupe(out)


def dedupe(events: list[dict]) -> list[dict]:
    """One row per real drop: a renamed stock comes back under both tickers, with the same close and volume. The listed one
    comes first, so it's the one kept."""
    seen, out = set(), []
    for e in events:
        key = (e["date"], e["close"], e["volume"])
        if key not in seen:
            seen.add(key)
            out.append(e)
    return sorted(out, key=lambda e: (e["date"], e["move_pct"], e["symbol"]))


def biggest(events: list[dict]) -> list[dict]:
    """The PER_DAY biggest drops of each day, from events sorted by get_drops."""
    n: dict[str, int] = {}
    out = []
    for e in events:
        n[e["date"]] = n.get(e["date"], 0) + 1
        if n[e["date"]] <= PER_DAY:
            out.append(e)
    return out


# ---- 4. the news behind each

def news_window(e: dict) -> tuple[datetime, datetime]:
    """What the live check sees at CHECKED_AT on the day of the drop: 48 hours back, or to the close before if that's
    earlier (a Monday)."""
    end = datetime.fromisoformat(f"{e['date']}T{CHECKED_AT}").replace(tzinfo=ET)
    return min(end - timedelta(hours=48), datetime.fromisoformat(f"{e['prev']}T{books.CLOSE}").replace(tzinfo=ET)), end


def get_headlines(get, data: Path, events: list[dict]) -> dict[str, dict]:
    """{event id: {"headlines": [[time, how many tickers it's tagged with, text], ...], "known": does the source cover the
    stock}}, one file a month."""
    months: dict[str, dict[str, list[dict]]] = {}
    for e in events:
        months.setdefault(e["date"][:7], {}).setdefault(e["date"], []).append(e)
    out = {}
    for month, days in sorted(months.items()):
        path = data / "news" / f"{month}.json"
        if not path.exists():
            got = {}
            for evs in days.values():
                windows = {e["symbol"]: news_window(e) for e in evs}
                start, end = min(w[0] for w in windows.values()), max(w[1] for w in windows.values())
                items = [n for p in _pages(get, news.ALPACA_NEWS_URL, {
                    "symbols": ",".join(windows), "start": start.isoformat(), "end": end.isoformat(), "limit": 50,
                    "sort": "asc", "include_content": "false"}) for n in p.get("news") or []]
                for e in evs:
                    lo, hi = windows[e["symbol"]]
                    mine = [[n["created_at"], len(n.get("symbols") or []), n.get("headline") or ""] for n in items
                            if e["symbol"] in (n.get("symbols") or [])
                            and lo <= datetime.fromisoformat(n["created_at"].replace("Z", "+00:00")) <= hi]
                    known = bool(mine)
                    if not known:
                        page = next(_pages(get, news.ALPACA_NEWS_URL, {
                            "symbols": e["symbol"], "start": (hi - timedelta(days=KNOWN_DAYS)).isoformat(),
                            "end": hi.isoformat(), "limit": 1, "include_content": "false"}))
                        known = bool(page.get("news"))
                    got[e["id"]] = {"headlines": mine, "known": known}
            _save(path, got)
            _say(f"headlines: {month}")
        out.update(_load(path))
    return out


SHARE_CLASS = re.compile(r"\b(CLASS [A-Z]\b|COMMON|ORDINARY|AMERICAN DEPOSITARY|DEPOSITARY|ADSS?\b|ADRS?\b|SUBORDINATE|"
                         r"SHARES OF|NEW\b).*")
SUFFIX = re.compile(r"( (INC|INCORPORATED|CORP|CORPORATION|CO|COMPANY|LTD|LIMITED|PLC|LLC|LP|NV|SA|AG|THE))+$")


def company_key(name: str) -> str:
    """A company's name in the form Alpaca's list and EDGAR's index can meet in."""
    n = re.sub(r"/[A-Z ]{2,}/?$", "", name.upper().strip())  # EDGAR's "/DE/"
    n = SHARE_CLASS.sub("", n)
    n = re.sub(r"\s+", " ", re.sub(r"[^A-Z0-9 ]", " ", n.replace(".", "").replace("'", "").replace("&", " AND "))).strip()
    return SUFFIX.sub("", re.sub(r"^THE ", "", n)).strip()


def index_rows(raw: bytes, ciks: set[int], keys: set[str]) -> list[list]:
    """[cik, company key, filing date] for every FORMS filing in one quarter's index by a company we ask about."""
    out = []
    for line in raw.decode("latin-1").splitlines():
        part = line.split("|")
        if len(part) != 5 or part[2] not in FORMS:
            continue
        key = company_key(part[1])
        if int(part[0]) in ciks or key in keys:
            out.append([int(part[0]), key, part[3]])
    return out


def get_filings(get, data: Path, events: list[dict]) -> dict[str, bool | None]:
    """{event id: did the company file one of FORMS from the session before through the day of the drop}, None when the
    company isn't found in EDGAR's index. A listed ticker is looked up by its company number, a gone one by name."""
    by_ticker = {}
    for e in events:
        if e["listed"] and e["symbol"] not in by_ticker:
            try:
                by_ticker[e["symbol"]] = news.cik(e["symbol"], get=get)
            except ValueError:
                by_ticker[e["symbol"]] = None
    ciks = {c for c in by_ticker.values() if c}
    keys = {k for e in events if (k := company_key(e["name"]))}
    dates: dict[int, set[str]] = {}
    names: dict[str, set[int]] = {}
    quarters = sorted({(int(d[:4]), (int(d[5:7]) + 2) // 3) for e in events for d in (e["prev"], e["date"])})
    for year, q in quarters:
        path = data / "filings" / f"{year}Q{q}.json"
        if not path.exists():
            raw = get(INDEX_URL.format(year=year, q=q), news.sec_headers())
            _save(path, index_rows(gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw, ciks, keys))
            _say(f"filing index: {year} Q{q}")
        for c, key, day in _load(path):
            dates.setdefault(c, set()).add(day)
            names.setdefault(key, set()).add(c)
    out = {}
    for e in events:
        c = by_ticker.get(e["symbol"]) if e["listed"] else None
        mine = {c} if c else names.get(company_key(e["name"]), set())
        out[e["id"]] = any(e["prev"] <= d <= e["date"] for c in mine for d in dates.get(c, ())) if mine else None
    return out


# ---- the whole download

def download(data: Path = DATA, listing: Path | None = None, get=fetch, daily=None) -> dict:
    """Fetch what's missing and write checked.json, the drops with their news, and spy.json. Counts only, no returns."""
    from . import market

    _keys(), news.sec_headers()  # both are needed: say so now, not in an hour
    spy_path = data / "spy.json"
    if not spy_path.exists():
        closes = (daily or market.daily_closes)("SPY", date.fromisoformat(FIRST))
        if not closes:
            raise ValueError("no SPY prices from Yahoo; try again later")
        _save(spy_path, {d: c for d, c in closes.items() if d <= LAST})
    tickers = get_universe(get, data, listing)
    _say(f"{len(tickers)} tickers, {sum(not t['listed'] for t in tickers.values())} of them gone")
    liquid = get_liquid(get, data, tickers)
    every = get_drops(get, data, tickers, liquid)
    events = biggest(every)
    _say(f"{len(every)} drops, {len(events)} to check for news")
    heads = get_headlines(get, data, events)
    filed = get_filings(get, data, events)
    checked = [{**e, **heads[e["id"]], "filed": filed[e["id"]]} for e in events]
    _save(data / "checked.json", checked)
    return counts(checked, tickers)


def counts(checked: list[dict], tickers: dict) -> dict:
    n = max(1, len(checked))
    return {"tickers": len(tickers), "gone_tickers": sum(not t["listed"] for t in tickers.values()),
            "drops_checked": len(checked), "in_stocks_now_gone_pct": round(sum(not e["listed"] for e in checked) / n * 100, 1),
            "found_in_edgar_pct": round(sum(e["filed"] is not None for e in checked) / n * 100, 1),
            "covered_by_headlines_pct": round(sum(e["known"] for e in checked) / n * 100, 1),
            "no_company_name": sum(not e["name"] for e in checked)}
