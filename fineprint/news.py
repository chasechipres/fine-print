"""What to read: recent SEC filings (EDGAR) and news headlines (Alpaca's news API) for a ticker.

Robinhood's MCP has scans, quotes, bars and filings, but its filings show up hours late and it has no news, so
the read step gets its text here. Both sources are read-only and free:

- EDGAR (no account): set FP_SEC_USER_AGENT to "<app name> <contact email>". The SEC asks every automated client
  to name itself and a contact; requests without it are refused there, so this refuses them first.
- Alpaca news (a free Alpaca account; the Benzinga feed): set ALPACA_API_KEY_ID and ALPACA_API_SECRET_KEY.

Set them in the shell, or in a .env file at the repo root (git-ignored; never committed). `fp news SYMBOL` lists
what's new; `fp news --text URL` fetches one filing or article as plain text for the read.
"""

import functools
import html
import json
import os
import re
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import paths

TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik:010d}.json"
ARCHIVE_URL = "https://www.sec.gov/Archives/edgar/data/{cik}/{acc}/{doc}"
ALPACA_NEWS_URL = "https://data.alpaca.markets/v1beta1/news"
EVENT_FORMS = ("8-K", "8-K/A", "6-K", "4", "S-1", "S-3", "424B5", "424B3", "SC 13D", "SC 13G", "10-Q", "10-K")
MAX_TEXT = 20_000  # characters of a document handed to the read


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
        out.append({"form": form, "accepted": accepted.isoformat(), "items": recent.get("items", [""] * (i + 1))[i],
                    "description": recent.get("primaryDocDescription", [""] * (i + 1))[i],
                    "url": ARCHIVE_URL.format(cik=c, acc=acc.replace("-", ""), doc=recent["primaryDocument"][i])})
    return sorted(out, key=lambda f: f["accepted"], reverse=True)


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


def to_text(raw: bytes, limit: int = MAX_TEXT) -> str:
    """A filing or article as plain text: tags and scripts dropped, entities decoded, whitespace squeezed."""
    text = html.unescape(TAG_RE.sub(" ", raw.decode("utf-8", errors="replace"))).replace("\xa0", " ")
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text).strip()
    return text if len(text) <= limit else text[:limit] + f"\n[... cut at {limit} characters]"


def document(url: str, get=_get, limit: int = MAX_TEXT) -> str:
    """One filing or article as plain text, cut to `limit` characters."""
    host = urllib.parse.urlparse(url).hostname or ""
    headers = sec_headers() if host.endswith("sec.gov") else {"User-Agent": "fine-print"}
    return to_text(get(url, headers), limit)


def gather(symbol: str, hours: float = 36, get=_get) -> dict:
    """Filings and headlines together; a source that isn't configured or fails says why instead."""
    out: dict = {"symbol": symbol.upper(), "hours": hours}
    for name, fn in (("filings", filings), ("news", headlines)):
        try:
            out[name] = fn(symbol, hours, get=get)
        except Exception as e:
            out[f"{name}_error"] = f"{type(e).__name__}: {e}"
    return out
