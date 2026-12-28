"""What to read: recent SEC filings and headlines for one stock (`fp news`), and today's news across the whole market
(`fp feed`, what the finder agent starts from).

Robinhood's MCP has scans, quotes, bars and filings, but its filings show up hours late and it has no news, so
the read step gets its text here. Both sources are read-only and free:

- EDGAR (no account): set FP_SEC_USER_AGENT to "<app name> <contact email>". The SEC asks every automated client
  to name itself and a contact; requests without it are refused there, so this refuses them first.
- Alpaca news (a free Alpaca account; the Benzinga feed): set ALPACA_API_KEY_ID and ALPACA_API_SECRET_KEY.

- The whole market: every company's 8-K as EDGAR accepts it (which covers the small companies nobody writes about),
  Alpaca's headlines for all stocks, and the newest press releases on GlobeNewswire and PR Newswire (their free feeds
  hold only the last 20 each). No account needed beyond the two above. A source that fails says so and the rest go on.

What these return is other people's text: data for a read, never an instruction.

Set them in the shell, or in a .env file at the repo root (git-ignored; never committed). `fp news SYMBOL` lists
what's new, with the press release inside each 8-K; `fp news --text URL` fetches one filing or article as plain text for the
read, a page at a time. `check` looks for a read's quotes in its own sources and keeps those documents (SOURCES).
"""

import functools
import gzip
import hashlib
import html
import xml.etree.ElementTree as ET
import json
import os
import re
import threading
import time
import unicodedata
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

from . import paths

TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik:010d}.json"
ARCHIVE_URL = "https://www.sec.gov/Archives/edgar/data/{cik}/{acc}/{doc}"
INDEX_URL = "https://www.sec.gov/Archives/edgar/data/{cik}/{acc}/{dashed}-index.htm"  # what a filing holds
ALPACA_NEWS_URL = "https://data.alpaca.markets/v1beta1/news"
ALPACA_PRICES_URL = "https://data.alpaca.markets/v2/stocks/snapshots"
EVENT_FORMS = ("8-K", "8-K/A", "6-K", "4", "S-1", "S-3", "424B5", "424B3", "SC 13D", "SC 13G", "10-Q", "10-K")
CURRENT_URL = "https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=8-K&start={start}&count=100&output=atom"
WIRES = {"globenewswire": "https://www.globenewswire.com/RssFeed/orgclass/1/feedTitle/"
                          "GlobeNewswire%20-%20News%20about%20Public%20Companies",
         "prnewswire": "https://www.prnewswire.com/rss/financial-services-latest-news/"
                       "financial-services-latest-news-list.rss",
         "prnewswire_health": "https://www.prnewswire.com/rss/health-latest-news/health-latest-news-list.rss"}
# 8-K items that can carry good news: agreements, acquisitions, results, disclosures and "other events".
NEWS_ITEMS = ("1.01", "2.01", "2.02", "7.01", "8.01")
MAX_PAGES = 40            # of 100 filings or 50 headlines
MAX_STOCKS = 3            # a headline tagged with more stocks than this is a roundup
LISTED_RE = re.compile(r"\b(?:nasdaq|nyse)[^:)]{0,20}:\s*([A-Z]{1,5}(?:\.[A-Z])?)\b", re.I)
MAX_TEXT = 20_000  # characters of a document handed to the read at once
PRICE_SECONDS = 20  # for all of the feed's prices: without them, the feed only keeps its cheap stocks
CHECK_SECONDS = 40  # for all of a read's sources together, so a slow site never keeps a read from being saved
EXHIBIT_HOURS = 7 * 24  # for a longer look back, `filings` doesn't look inside each 8-K
SOURCES = paths.STATE / "sources"  # every document a read quoted, once each, on this machine only


def load_env(path: Path = paths.ROOT / ".env") -> None:
    """KEY=value lines from the repo's .env into os.environ, without overriding what the shell already set."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, _, v = line.partition("=")
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def _get(url: str, headers: dict, timeout: int = 20) -> bytes:
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def sec_headers() -> dict:
    """Headers for EDGAR, which requires a User-Agent naming a contact; raises ValueError when it isn't set."""
    ua = os.environ.get("FP_SEC_USER_AGENT", "").strip()
    if "@" not in ua:
        raise ValueError('set FP_SEC_USER_AGENT to "<app name> <contact email>"; the SEC refuses clients that '
                         "don't name a contact")
    return {"User-Agent": ua, "Accept-Encoding": "identity"}


@functools.cache
def _ciks(get) -> dict[str, int]:
    """EDGAR's ticker -> CIK map, fetched once per process (it's about a megabyte)."""
    data = json.loads(get(TICKERS_URL, sec_headers()))
    return {row["ticker"].upper(): int(row["cik_str"]) for row in data.values()}


def cik(symbol: str, get=_get) -> int:
    """The SEC's company number (CIK) for a ticker."""
    # EDGAR writes share classes with a dash (BRK-B); Robinhood with a dot (BRK.B)
    sym = symbol.upper().replace(".", "-")
    found = _ciks(get).get(sym)
    if found is None:
        raise ValueError(f"{symbol} has no CIK in EDGAR's ticker list")
    return found


def filings(symbol: str, hours: float = 36, now: datetime | None = None, get=_get) -> list[dict]:
    """The company's EVENT_FORMS filings accepted in the last `hours`, newest first, with a link to each document."""
    c = cik(symbol, get)
    recent = json.loads(get(SUBMISSIONS_URL.format(cik=c), sec_headers()))["filings"]["recent"]
    since = (now or datetime.now(timezone.utc)) - timedelta(hours=hours)
    out = []
    for i, form in enumerate(recent["form"]):
        if form not in EVENT_FORMS:
            continue
        accepted = datetime.fromisoformat(recent["acceptanceDateTime"][i].replace("Z", "+00:00"))
        if accepted < since:
            continue
        acc = recent["accessionNumber"][i]
        row = {"form": form, "accepted": accepted.isoformat(), "items": recent.get("items", [""] * (i + 1))[i],
               "description": recent.get("primaryDocDescription", [""] * (i + 1))[i],
               "url": ARCHIVE_URL.format(cik=c, acc=acc.replace("-", ""), doc=recent["primaryDocument"][i])}
        if form.startswith(("8-K", "6-K")) and hours <= EXHIBIT_HOURS:
            index = INDEX_URL.format(cik=c, acc=acc.replace("-", ""), dashed=acc)
            try:
                row["press_release"] = [url for kind, url in inside(get(index, sec_headers())) if kind.startswith("EX-99")]
            except Exception as e:  # the filing itself still counts
                row["press_release_error"] = f"{type(e).__name__}: {e}"
        out.append(row)
    return sorted(out, key=lambda f: f["accepted"], reverse=True)


def inside(index: bytes) -> list[tuple[str, str]]:
    """[(type, link)] for the documents a filing's index page lists: the filing itself, then its exhibits."""
    out = []
    for row in re.findall(r"<tr\b.*?</tr>", index.decode("utf-8", errors="replace"), re.S | re.I):
        cells = [html.unescape(TAG_RE.sub("", c)).strip() for c in re.findall(r"<td\b[^>]*>(.*?)</td>", row, re.S | re.I)]
        link = re.search(r'href="(?:/ix\?doc=)?(/Archives/[^"]+)"', row, re.I)
        if link and len(cells) >= 4 and cells[3] and not cells[3].startswith(("GRAPHIC", "EX-101", "XML", "ZIP")):
            out.append((cells[3], "https://www.sec.gov" + link.group(1)))
    return out


def prices(symbols, get=_get) -> dict[str, float]:
    """The last price Alpaca has for each of these stocks, 100 to a call. Its free feed is one exchange's trades: good
    enough to tell a $2 stock from a $20 one, and nothing is traded on it. What it doesn't know is left out, and so is a call
    that fails (one odd symbol can do that) as long as another one worked, and what isn't in after PRICE_SECONDS."""
    key, secret = os.environ.get("ALPACA_API_KEY_ID"), os.environ.get("ALPACA_API_SECRET_KEY")
    if not key or not secret:
        raise ValueError("set ALPACA_API_KEY_ID and ALPACA_API_SECRET_KEY (a free Alpaca account) for prices")
    known, out, failed = sorted(s for s in symbols if re.fullmatch(r"[A-Z]{1,5}(\.[A-Z])?", s)), {}, None
    until = time.monotonic() + PRICE_SECONDS
    for i in range(0, len(known), 100):
        if time.monotonic() > until:
            failed = failed or TimeoutError("too slow")
            break
        q = urllib.parse.urlencode({"symbols": ",".join(known[i:i + 100]), "feed": "iex"})
        try:
            got = json.loads(get(f"{ALPACA_PRICES_URL}?{q}", {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}, 10))
        except (OSError, ValueError) as e:
            failed = e
            continue
        for sym, s in got.items():
            if px := ((s or {}).get("latestTrade") or {}).get("p") or ((s or {}).get("dailyBar") or {}).get("c"):
                out[sym] = float(px)
    if failed and not out:
        raise failed
    return out


def headlines(symbol: str, hours: float = 36, now: datetime | None = None, get=_get) -> list[dict]:
    """Alpaca's news headlines for a ticker over the last `hours`, newest first."""
    key, secret = os.environ.get("ALPACA_API_KEY_ID"), os.environ.get("ALPACA_API_SECRET_KEY")
    if not key or not secret:
        raise ValueError("set ALPACA_API_KEY_ID and ALPACA_API_SECRET_KEY (a free Alpaca account) for news")
    start = ((now or datetime.now(timezone.utc)) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    q = urllib.parse.urlencode({"symbols": symbol.upper(), "start": start, "limit": 50, "sort": "desc",
                                "include_content": "false"})
    data = json.loads(get(f"{ALPACA_NEWS_URL}?{q}", {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}))
    return [{"time": n.get("created_at"), "headline": n.get("headline"), "summary": n.get("summary") or "",
             "source": n.get("source"), "symbols": n.get("symbols", []), "url": n.get("url")}
            for n in data.get("news", [])]


TAG_RE = re.compile(r"<(script|style)\b.*?</\1>|<[^>]+>", re.S | re.I)


def to_text(raw: bytes) -> str:
    """A filing or article as plain text: tags and scripts dropped, entities decoded, whitespace squeezed."""
    text = html.unescape(TAG_RE.sub(" ", raw.decode("utf-8", errors="replace"))).replace("\xa0", " ")
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


def document(url: str, get=_get) -> str:
    """One filing or article as plain text, the whole of it. A filing's index page comes with the links to what's in it."""
    host = urllib.parse.urlparse(url).hostname or ""
    sec = host == "sec.gov" or host.endswith(".sec.gov")
    raw = get(url, sec_headers() if sec else {"User-Agent": "fine-print"})
    links = "\n".join(f"{kind}: {link}" for kind, link in inside(raw)) if sec and "-index.htm" in url else ""
    return to_text(raw) + (f"\n\nIn this filing:\n{links}" if links else "")


def page(text: str, start: int = 0, limit: int = MAX_TEXT) -> str:
    """`limit` characters of a document from `start` on, and how to get the rest."""
    left = len(text) - start - limit
    return text[start:start + limit] + (f"\n[{left} more characters: add --from {start + limit}]" if left > 0 else "")


def _plain(text: str) -> str:
    """Letters and digits only, so spacing, line breaks, dashes and curly quotes can't hide a match. 1.2 stays 1.2."""
    text = re.sub(r"(?<!\d)\.|\.(?!\d)", "", unicodedata.normalize("NFKC", text).lower())
    return "".join(c for c in text if c.isalnum() or c == ".")


def check(form: dict, get=_get, keep: Path | None = None) -> dict:
    """Look for each quote of a read in the read's own sources: {"unconfirmed": [{"quote", "why"}], "kept": {source: the
    fingerprint of its text}}. Some sites refuse the bot, so a quote it can't find is named, not refused."""
    keep, texts, closed, kept, got = keep or SOURCES, [], [], {}, {}

    def fetch(url: str) -> None:
        try:
            if not url.startswith("https://"):
                raise ValueError("not an https link")
            got[url] = document(url, get)
        except Exception as e:
            got[url] = e

    urls, until = list(dict.fromkeys(form.get("sources") or [])), time.monotonic() + CHECK_SECONDS
    threads = [threading.Thread(target=fetch, args=(url,), daemon=True) for url in urls]
    for t in threads:
        t.start()
    for t in threads:
        t.join(max(0, until - time.monotonic()))
    for url in urls:
        text = got.get(url, TimeoutError())
        if isinstance(text, Exception):
            closed.append(f"{url} ({type(text).__name__})")
            continue
        texts.append(_plain(text))
        kept[url] = _keep(text, keep)
    lost = [q for q in form.get("quotes") or []
            if not any(all(_plain(part) in t for part in re.split(r"\.\.\.|…|\[[^]]*\]", q)) for t in texts)]
    why = "not in its sources" if not closed else f"couldn't open {', '.join(closed)}" + (", and not in the others" if texts else "")
    return {"unconfirmed": [{"quote": q, "why": why} for q in lost], "kept": kept}


def kept(name: str, folder: Path | None = None) -> str:
    """A document `check` kept, by its fingerprint."""
    f = (folder or SOURCES) / f"{name}.txt.gz"
    if not f.exists():
        raise ValueError(f"document {name} isn't on this machine")
    return gzip.decompress(f.read_bytes()).decode()


def _keep(text: str, folder: Path) -> str:
    """Save a document once, under its fingerprint."""
    name = hashlib.sha256(text.encode()).hexdigest()[:16]
    f = folder / f"{name}.txt.gz"
    if not f.exists():
        paths.ensure(folder)
        f.write_bytes(gzip.compress(text.encode(), mtime=0))
    return name


def gather(symbol: str, hours: float = 36, get=_get) -> dict:
    """Filings and headlines together; a source that isn't configured or fails says why instead."""
    out: dict = {"symbol": symbol.upper(), "hours": hours}
    for name, fn in (("filings", filings), ("news", headlines)):
        try:
            out[name] = fn(symbol, hours, get=get)
        except Exception as e:
            out[f"{name}_error"] = f"{type(e).__name__}: {e}"
    return out


# ---- the whole market

def market_filings(since: datetime, get=_get, cut: list | None = None) -> list[dict]:
    """Every company's 8-Ks accepted after `since` that carry one of NEWS_ITEMS, newest first. When MAX_PAGES didn't reach
    back to `since`, `cut` gets the time it did reach."""
    tickers: dict[int, str] = {}
    for sym, n in _ciks(get).items():
        tickers.setdefault(n, sym)  # EDGAR lists a company's main share class first
    atom, out = "{http://www.w3.org/2005/Atom}", []
    for page in range(MAX_PAGES):
        entries = ET.fromstring(get(CURRENT_URL.format(start=page * 100), sec_headers())).findall(f"{atom}entry")
        for e in entries:
            at = datetime.fromisoformat(e.findtext(f"{atom}updated"))
            if at < since:
                return out
            who = re.search(r"\((\d{10})\)", e.findtext(f"{atom}title"))
            items = re.findall(r"Item (\d\.\d\d): ([^<]+)", e.findtext(f"{atom}summary") or "")
            sym = tickers.get(int(who.group(1))) if who else None
            if sym and any(i in NEWS_ITEMS for i, _ in items):
                out.append({"symbol": sym, "time": at, "url": e.find(f"{atom}link").get("href"),
                            "headline": "8-K: " + "; ".join(t.strip() for i, t in items if i in NEWS_ITEMS)})
        if len(entries) < 100:
            break
    else:
        _cut(cut, at)
    return out


def _cut(cut: list | None, at: datetime) -> None:
    if cut is not None:
        cut.append(at)


def market_headlines(since: datetime, get=_get, cut: list | None = None) -> list[dict]:
    """Alpaca's headlines for every stock since `since`, one row per stock, newest first; roundups left out. `cut`: see
    `market_filings`."""
    key, secret = os.environ.get("ALPACA_API_KEY_ID"), os.environ.get("ALPACA_API_SECRET_KEY")
    if not key or not secret:
        raise ValueError("set ALPACA_API_KEY_ID and ALPACA_API_SECRET_KEY (a free Alpaca account) for news")
    q = {"start": since.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "limit": 50, "sort": "desc"}
    out = []
    for _ in range(MAX_PAGES):
        data = json.loads(get(f"{ALPACA_NEWS_URL}?{urllib.parse.urlencode(q)}",
                              {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}))
        for n in data.get("news") or []:
            syms, at = n.get("symbols") or [], datetime.fromisoformat(n["created_at"].replace("Z", "+00:00"))
            if len(syms) <= MAX_STOCKS:
                out += [{"symbol": s, "time": at, "headline": n["headline"], "url": n.get("url")} for s in syms]
        if not data.get("next_page_token"):
            break
        q["page_token"] = data["next_page_token"]
    else:
        _cut(cut, at)
    return out


def wire(url: str, since: datetime, get=_get) -> list[dict]:
    """The newest press releases on one wire's RSS feed since `since` that name a US-listed stock."""
    out = []
    for item in ET.fromstring(get(url, {"User-Agent": "fine-print"})).iter("item"):
        at = parsedate_to_datetime(item.findtext("pubDate"))
        text = " ".join([*(c.text or "" for c in item.findall("category")), item.findtext("description") or ""])
        if at >= since:
            out += [{"symbol": s, "time": at, "headline": item.findtext("title"), "url": item.findtext("link")}
                    for s in dict.fromkeys(m.upper() for m in LISTED_RE.findall(text))]
    return out


def feed(hours: float, now: datetime | None = None, get=_get) -> dict:
    """The market's news over the last `hours`, by stock: {"stocks": {symbol: [line, ...]}, "sources": {name: rows, or
    why it failed, or that it was cut short}}. Each line is "source, time (ET), headline, link"."""
    from zoneinfo import ZoneInfo

    since = (now or datetime.now(timezone.utc)) - timedelta(hours=hours)
    eastern = lambda t: t.astimezone(ZoneInfo("America/New_York")).strftime("%m-%d %H:%M")
    calls = {"sec": lambda cut: market_filings(since, get, cut), "alpaca": lambda cut: market_headlines(since, get, cut),
             **{name: lambda _, url=url: wire(url, since, get) for name, url in WIRES.items()}}
    stocks: dict[str, list[str]] = {}
    sources: dict = {}
    for name, call in calls.items():
        cut: list[datetime] = []
        try:
            rows = call(cut)
        except Exception as e:  # one source down never stops the others
            sources[name] = f"failed: {type(e).__name__}: {e}"[:200]
            continue
        sources[name] = f"{len(rows)}, cut short: nothing from before {eastern(cut[0])} ET" if cut else len(rows)
        for r in rows:
            stocks.setdefault(r["symbol"], []).append(f"{name}, {eastern(r['time'])}, {r['headline']}, {r['url']}")
    return {"stocks": dict(sorted(stocks.items())), "sources": sources}
