"""Rank a scan's movers by today's activity against a normal day, so the busiest are looked at first.

The scanner's `dayVolume(session="all")` column still shows yesterday's volume at 9:00 ET, so sorting by it ranks
them by how busy they were yesterday, and a stock moving on fresh news can fall below the cut (on 2026-12-16 JBL, up 19%
on earnings, came 17th). `get_equity_fundamentals` with bounds "extended" gives today's volume so far (pre-market
included) and its date, so the rank comes from there instead:

    rel_volume_pct  today's volume / the 30-day average volume x 100 (the plain average when there's no 30-day
                    one), to one decimal: how active the stock is this morning against a normal day. None, with a
                    note, when the row's market_date isn't today (the volume is an older day's) or a number is
                    missing
    order           rows with a rel_volume_pct first, highest first; then today's volume, highest first; then
                    the gap, biggest first. A symbol is ranked once, and so is a company: of two share classes
                    (GOOG and GOOGL were both read on 2026-12-21) the higher-ranked one is read

`rank()` returns the top N to read, the rest (ranked out), the second share classes and how many rows had no volume for
today.
"""

import math
from datetime import date

# The other share classes of a company, by the class they're matched to. Same news, so one read covers both.
SHARE_CLASS = {"GOOG": "GOOGL", "FOX": "FOXA", "NWS": "NWSA", "UA": "UAA", "BRK.A": "BRK.B", "BF.A": "BF.B",
               "LEN.B": "LEN", "HEI.A": "HEI", "Z": "ZG", "LBRDK": "LBRDA", "LBTYK": "LBTYA", "LILAK": "LILA",
               "FWONK": "FWONA", "BATRK": "BATRA", "RUSHB": "RUSHA", "MOG.B": "MOG.A", "PBR.A": "PBR",
               "CWEN.A": "CWEN", "UHAL.B": "UHAL"}


def _num(v) -> float | None:
    """A number from the API's strings; None for blanks, bad values and NaN."""
    if v is None or isinstance(v, bool):
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(x) else x


def score(row: dict, day: date) -> dict:
    """One row with its rel_volume_pct (or None and a note)."""
    sym = str(row.get("symbol", "")).strip().upper()
    vol = _num(row.get("volume"))
    avg = _num(row.get("average_volume_30_days")) or _num(row.get("average_volume"))
    out = {"symbol": sym, "gap_pct": _num(row.get("gap_pct")), "volume": vol, "average_volume": avg,
           "market_date": row.get("market_date"), "rel_volume_pct": None}
    if row.get("market_date") != day.isoformat():
        out["note"] = f"volume is from {row.get('market_date') or 'an unknown day'}, not {day.isoformat()}"
    elif vol is None:
        out["note"] = "no volume"
    elif not avg:
        out["note"] = "no average volume"
    else:
        out["rel_volume_pct"] = round(vol / avg * 100, 1)
    return out


def rank(rows: list[dict], day: date, top: int = 15) -> dict:
    """The movers, busiest first: {date, read: the top N, ranked_out, same_company, no_volume_today}."""
    seen, scored = set(), []
    for row in rows:
        s = score(row, day)
        if not s["symbol"] or s["symbol"] in seen:
            continue
        seen.add(s["symbol"])
        scored.append(s)
    today = lambda s: s["volume"] if s["rel_volume_pct"] is not None and s["volume"] is not None else -1.0
    scored.sort(key=lambda s: (s["rel_volume_pct"] is None, -(s["rel_volume_pct"] or 0), -today(s),
                               -(s["gap_pct"] if s["gap_pct"] is not None else -math.inf)))
    companies, same = {}, []
    for s in scored:
        first = companies.setdefault(SHARE_CLASS.get(s["symbol"], s["symbol"]), s["symbol"])
        if first != s["symbol"]:
            same.append({**s, "same_company_as": first})
    scored = [s for s in scored if companies[SHARE_CLASS.get(s["symbol"], s["symbol"])] == s["symbol"]]
    for i, s in enumerate(scored, 1):
        s["rank"] = i
    return {"date": day.isoformat(), "read": scored[:top], "ranked_out": scored[top:],
            "same_company": same,
            "no_volume_today": sum(s["rel_volume_pct"] is None for s in scored)}


def rows_from(data) -> list[dict]:
    """The rows from a list, a raw get_equity_fundamentals answer ({"data": {"results": [...]}}) or a list of them."""
    if isinstance(data, dict):
        data = (data.get("data") or {}).get("results", data.get("results"))
    elif isinstance(data, list) and data and all(isinstance(d, dict) and "data" in d for d in data):
        data = [r for d in data for r in rows_from(d)]  # several answers (20 symbols a call)
    if not isinstance(data, list) or not all(isinstance(r, dict) for r in data):
        raise ValueError("expected a list of rows, or a get_equity_fundamentals answer with data.results")
    return data
