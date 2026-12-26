"""Every row of a pre-market scan, and why each name was dropped before the reads.

Robinhood's `preview_scan` returns at most 200 rows (its `total_items` says how many matched), sorted by the last
price, highest first. On 2026-12-17 the large-cap scan matched 369 names and returned 200, so the 169 cheapest
were never seen. This merges the pages of one scan, says when it's still short and where the next page starts,
and screens the rows:

    pages       one scan run as several `preview_scan` calls, each with a lower price ceiling. Sorted by last
                price, every name a page missed has a last price at or below the page's lowest; it gaps up, so its
                previous close (`price`, the filter) is below that: the next page adds `price` below the page's
                lowest last price. Rows seen twice count once
    complete    the last page returned every match, and the pages hold at least the first page's total_items
    skipped     by reason, in this order: blocked (`fp blocks`, or a leveraged fund on a blocked stock), a
                leveraged or inverse fund (leveraged.is_fund: some carry a market cap, so a blank cap doesn't catch
                them), in the first scan (the large-cap scan), stale gap (the live-quote check), under the
                market-cap floor, no market cap (blank in the scan and in get_equity_fundamentals: most funds)
    needs_cap   blank caps that get_equity_fundamentals hasn't answered for yet: look them up, then run again
                with --caps

`screen()` returns the names to rank (`keep`), the ones still waiting on a market cap, and the skipped ones.

The evening cycle's scan (`--after-hours`) screens on the after-hours move, not the scanner's "% Change": after the
close, `changeFromCloseAllDayRatio` measures the whole day from the previous close (on 2026-12-17 it matched 396
names on a broad rally, none of them after-hours movers). That scan filters on `tradeAllDay.price > price * 1.04`
and carries an `AH chg` column (`tradeAllDay.price / price - 1`): the last trade, after hours included, against
today's official close. With `after_hours`, a row's `gap_pct` comes from that column, and paging uses it too.
"""

import math

from . import leveraged

MAX_ROWS = 200          # preview_scan's page size
MIN_CAP_B = 0.3         # the first scan's floor, $ billions
LARGE_CAP_B = 10.0      # the large-cap scan's floor

REASONS = ("blocked", "leveraged_fund", "in_first_scan", "stale_gap", "under_min_cap", "no_market_cap")
SYMBOL_KEYS = ("Symbol", "symbol")
CHANGE_KEYS = ("% Change", "change_from_close_ratio")
AH_KEYS = ("AH chg", "tradeAllDay.price / price - 1")   # the evening scan's after-hours move column
AH_COLUMN = {"display_name": "AH chg", "expression": "tradeAllDay.price / price - 1"}
LAST_KEYS = ("Last", "last")
PRICE_KEYS = ("price", "Price")
CAP_KEYS = ("Market cap", "Cap", "fundamental.marketCap", "market_cap")


def _num(v) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(x) else x


def _first(cols: dict, keys) -> object:
    for k in keys:
        if cols.get(k) not in (None, ""):
            return cols[k]
    return None


def page(answer, after_hours: bool = False) -> dict:
    """One preview_scan answer ({"data": {"result": ...}}, or the result itself) as {total_items, sorted_by, rows}.

    after_hours: `gap_pct` is the `AH chg` column (the move since today's close), not "% Change"."""
    res = answer
    if isinstance(res, dict) and isinstance(res.get("data"), dict):
        res = res["data"].get("result", res["data"])
    if not isinstance(res, dict) or not isinstance(res.get("results"), list):
        raise ValueError("expected a preview_scan answer with data.result.results")
    rows = []
    for r in res["results"]:
        cols = r.get("columns", r) if isinstance(r, dict) else {}
        sym = str(_first(cols, SYMBOL_KEYS) or "").strip().upper()
        if not sym:
            continue
        change = _num(_first(cols, AH_KEYS if after_hours else CHANGE_KEYS))
        cap = _num(_first(cols, CAP_KEYS))
        rows.append({"symbol": sym, "gap_pct": None if change is None else round(change * 100, 2),
                     "last": _num(_first(cols, LAST_KEYS)), "close": _num(_first(cols, PRICE_KEYS)),
                     "cap_b": None if cap is None else round(cap / 1e9, 3)})
    total = _num(res.get("total_items"))
    return {"total_items": int(total) if total is not None else len(rows), "sorted_by": res.get("sorted_by"),
            "rows": rows, "after_hours": after_hours}


def _sort(sorted_by) -> tuple[str, bool]:
    """(column, descending) from the answer's sorted_by: "Last desc", {"column": "Last", "direction": "desc"}..."""
    if isinstance(sorted_by, dict):
        col = str(sorted_by.get("column") or sorted_by.get("display_name") or sorted_by.get("expression") or "")
        way = str(sorted_by.get("direction") or sorted_by.get("order") or "desc")
    else:
        parts = str(sorted_by or "").split()
        col, way = (" ".join(parts[:-1]), parts[-1]) if len(parts) > 1 else ((parts or [""])[0], "desc")
    return col.strip().lower(), not way.strip().lower().startswith("asc")


def next_page(p: dict) -> dict | None:
    """Where the next page starts, for a page that came back short; None when it holds every match."""
    if p["total_items"] <= len(p["rows"]):
        return None
    col, desc = _sort(p["sorted_by"])
    lasts = [r["last"] for r in p["rows"] if r["last"] is not None]
    closes = [r["close"] for r in p["rows"] if r["close"] is not None]
    gaps = [r["gap_pct"] for r in p["rows"]]
    if col in ("last", "last price") and desc and lasts and all(g is not None and g > 0 for g in gaps):
        return {"add_filter": "price below", "value": min(lasts),
                "why": "every name this page missed last traded at or below its lowest last price, and gaps up"}
    if col == "price" and closes:
        if desc:
            return {"add_filter": "price below", "value": round(min(closes) + 0.01, 2),
                    "why": "every name this page missed closed at or below its lowest price"}
        return {"add_filter": "price above", "value": round(max(closes) - 0.01, 2),
                "why": "every name this page missed closed at or above its highest price"}
    return {"add_filter": None, "value": None,
            "why": f"sorted by {p['sorted_by']!r}: split the scan by price bands by hand until each fits in "
                   f"{MAX_ROWS} rows"}


def merge(pages: list[dict]) -> dict:
    """The pages of one scan, in the order they were run: {complete, total_items, next_page, rows}."""
    if not pages:
        raise ValueError("no scan pages")
    rows, seen = [], set()
    for p in pages:
        for r in p["rows"]:
            if r["symbol"] not in seen:
                seen.add(r["symbol"])
                rows.append(r)
    nxt = next_page(pages[-1])
    complete = nxt is None and len(rows) >= pages[0]["total_items"]
    out = {"complete": complete, "total_items": pages[0]["total_items"], "rows_seen": len(rows),
           "pages": [{"rows": len(p["rows"]), "total_items": p["total_items"], "sorted_by": p["sorted_by"]}
                     for p in pages],
           "next_page": nxt, "rows": rows}
    if nxt is None and not complete:
        out["note"] = (f"the pages hold {len(rows)} names but the first page matched {pages[0]['total_items']}: "
                       "a page is missing or its filters differ")
    return out


def caps_from(rows: list[dict]) -> dict[str, float | None]:
    """symbol -> market cap in $ billions (None when get_equity_fundamentals has none), from its rows."""
    out = {}
    for r in rows:
        sym = str(r.get("symbol", "")).strip().upper()
        if sym:
            cap = _num(r.get("market_cap"))
            out[sym] = None if cap is None else round(cap / 1e9, 3)
    return out


def screen(rows: list[dict], *, min_cap_b: float = MIN_CAP_B, blocked: dict[str, str] | None = None,
           caps: dict[str, float | None] | None = None, exclude: set[str] | None = None,
           stale: set[str] | None = None) -> dict:
    """{keep, needs_cap, skipped: {reason: [symbols]}, skipped_counts} for the merged rows."""
    blocked, caps, exclude, stale = blocked or {}, caps or {}, exclude or set(), stale or set()
    keep, needs_cap = [], []
    skipped = {k: [] for k in REASONS}
    for r in rows:
        s = r["symbol"]
        cap = r["cap_b"]
        if cap is None and s in caps:
            cap = caps[s]
        if s in blocked:
            skipped["blocked"].append(s)
        elif leveraged.is_fund(s):
            skipped["leveraged_fund"].append(s)
        elif s in exclude:
            skipped["in_first_scan"].append(s)
        elif s in stale:
            skipped["stale_gap"].append(s)
        elif cap is None and s not in caps:
            needs_cap.append(s)
        elif cap is None:
            skipped["no_market_cap"].append(s)
        elif cap < min_cap_b:
            skipped["under_min_cap"].append(s)
        else:
            keep.append({**r, "cap_b": cap})
    return {"keep": keep, "needs_cap": needs_cap, "skipped": skipped,
            "skipped_counts": {k: len(v) for k, v in skipped.items()}}


def blocked_symbols(active: dict[str, str], symbols) -> dict[str, str]:
    """The active blocks, plus any listed leveraged fund on a blocked stock."""
    out = dict(active)
    for s in symbols:
        u = leveraged.underlying(s)
        if s not in out and u and u[0] in active:
            out[s] = f"{active[u[0]]} (a fund on {u[0]})"
    return out


def run(pages: list[dict], **kw) -> dict:
    """Merge the pages and screen them: what `fp scan` prints."""
    m = merge(pages)
    rows = m.pop("rows")
    out = {**m, **screen(rows, **kw)}
    warnings = []
    if not m["complete"]:
        warnings.append("the scan is short: run the next page before ranking, or names go unread")
    if any(p.get("after_hours") for p in pages):
        out["gap"] = "after_hours"
        missing = [r["symbol"] for r in rows if r["gap_pct"] is None]
        if missing:
            out["no_after_hours_change"] = missing
            warnings.append(f"{len(missing)} rows have no after-hours move: run the scan again with the column "
                            f"{AH_COLUMN['display_name']!r} = {AH_COLUMN['expression']}")
    if warnings:
        out["warning"] = "; ".join(warnings)
    return out
