"""Catalyst reads: the fixed form Claude fills for each candidate, saved before any decision.

The LLM reports; code decides. A read records what the news and filings say about one ticker on one day, in
fixed fields with the quotes behind them, and `fp gate` turns it into a pass or a fail. Reads live in
private/reads/YYYY-MM-DD/SYMBOL.json (synced), and a read's id is "YYYY-MM-DD/SYMBOL": `fp journal` cites it as
`--source read:YYYY-MM-DD/SYMBOL`, so every decision points at the read behind it, and `fp calibrate` can later
check whether the reads' scores predicted anything. A ticker that is a Windows device name (CON, NUL, COM1, ...) is
saved as CON_.json so the folder checks out on Windows; its id stays YYYY-MM-DD/CON, and lookups also find a
CON.json saved before the rename.

Form fields (all required; null where the source doesn't say):
    ticker              the symbol
    catalyst_type       one of CATALYSTS ("none_found" when nothing explains the move)
    is_new              the information is public for the first time (not a rehash of older news)
    materiality         1-5: 1 noise, 2 minor, 3 real but small, 4 changes the outlook, 5 changes the company
    dollar_size_stated  a contract or deal gives a dollar figure (null when not a contract or deal)
    guidance_change_pct guidance raised (+) or cut (-) in %, or null when guidance isn't changed or stated
    quality             "operational", "one_time" or "mixed": where a beat came from (null when not earnings)
    gap_fits_news       "under", "fits" or "over": is the gap smaller, about right or bigger than the news?
    red_flags           any of RED_FLAGS
    quotes              exact sentences from the sources behind the fields (none needed for "none_found")
    sources             links or filing ids the quotes come from
    confidence          0-1: how sure the read is
    challenge           the second pass: {"verdict": "holds" | "weakened" | "broken", "notes": "..."}; it
                        never raises a read: "broken" means no trade, and "weakened" is kept for calibration
Optional: gap_pct (the pre-market gap, %; the inplay-long gate fails a read without it), summary (one line),
overnight (where the gap formed and the overnight volume: the object `fp overnight` prints; see overnight.py),
market_cap_b (the company's market value in $ billions, from the scan or get_equity_fundamentals; the gate's large-cap
path reads it).

Measured by code, not part of the form: `trend`, which `fp read add` stores on every read: ATR(14), ATR as % of
the close and ADX(14) with +DI/-DI, from the daily bars before the read's day (market.trend), or {"missing": why}
when there were none; `fp calibrate` and `fp quant --by-trend` group by it. `expected_move_pct`, and `expected_move`
with how it was reached, come from the ATR and the read's scores (moves.py): `fp opt` compares the number with the move
the option price implies and trades no option without it. A form's own `trend` or expected move is dropped. `rules` is the
version of the gate in force when the read was saved (gate.RULES), so a result can be split by it.
"""

import json
import re
from datetime import date, datetime
from pathlib import Path

from . import gate, moves, overnight, paths

READS = paths.READS
TICKER_RE = re.compile(r"[A-Z0-9][A-Z0-9-]*(\.[A-Z0-9-]+)?")  # BRK.B, BF-B; no path separators or '..'
# Names Windows reserves for devices, with or without an extension: a file named CON.json can't be checked out there.
RESERVED_NAMES = frozenset({"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
                            *(f"LPT{i}" for i in range(1, 10))})
CATALYSTS = ("earnings", "guidance", "contract", "fda", "product", "analyst", "m&a", "offering", "legal",
             "management", "macro", "none_found")
FIT = ("under", "fits", "over")
QUALITY = ("operational", "one_time", "mixed")
VERDICTS = ("holds", "weakened", "broken")
RED_FLAGS = ("dilution", "pending_offering", "going_concern", "reverse_split", "delisting", "halt", "short_report",
             "earnings_in_window", "stale_news", "promotion")
REQUIRED = ("ticker", "catalyst_type", "is_new", "materiality", "dollar_size_stated", "guidance_change_pct",
            "quality", "gap_fits_news", "red_flags", "quotes", "sources", "confidence", "challenge")


def validate(form: dict) -> list[str]:
    """Every problem with a form, or [] when it's complete and well formed."""
    if not isinstance(form, dict):
        return ["the read must be a JSON object"]
    errs = [f"missing field {k}" for k in REQUIRED if k not in form]
    if errs:
        return errs

    def bad(field, why):
        errs.append(f"{field}: {why} (got {form.get(field)!r})")

    if not isinstance(form["ticker"], str) or not TICKER_RE.fullmatch(form["ticker"].upper()):
        bad("ticker", "a symbol: letters, digits, '.' or '-'")
    if form["catalyst_type"] not in CATALYSTS:
        bad("catalyst_type", f"one of {', '.join(CATALYSTS)}")
    if not isinstance(form["is_new"], bool):
        bad("is_new", "true or false")
    m = form["materiality"]
    if isinstance(m, bool) or not isinstance(m, int) or not 1 <= m <= 5:
        bad("materiality", "a whole number 1-5")
    if form["dollar_size_stated"] not in (True, False, None):
        bad("dollar_size_stated", "true, false or null")
    g = form["guidance_change_pct"]
    if g is not None and (isinstance(g, bool) or not isinstance(g, (int, float))):
        bad("guidance_change_pct", "a number or null")
    if form["quality"] not in (*QUALITY, None):
        bad("quality", f"one of {', '.join(QUALITY)} or null")
    if form["gap_fits_news"] not in FIT:
        bad("gap_fits_news", f"one of {', '.join(FIT)}")
    flags = form["red_flags"]
    if not isinstance(flags, list) or any(f not in RED_FLAGS for f in flags):
        bad("red_flags", f"a list drawn from {', '.join(RED_FLAGS)}")
    found = form["catalyst_type"] != "none_found"
    for field in ("quotes", "sources"):
        v = form[field]
        if not isinstance(v, list) or any(not isinstance(x, str) or not x.strip() for x in v):
            bad(field, "a list of strings")
        elif found and not v:
            bad(field, "at least one, since a catalyst was found")
    c = form["confidence"]
    if isinstance(c, bool) or not isinstance(c, (int, float)) or not 0 <= c <= 1:
        bad("confidence", "a number 0-1")
    ch = form["challenge"]
    if not isinstance(ch, dict) or ch.get("verdict") not in VERDICTS or not str(ch.get("notes", "")).strip():
        bad("challenge", f'{{"verdict": one of {", ".join(VERDICTS)}, "notes": "the strongest case against"}}')
    gap = form.get("gap_pct")
    if gap is not None and (isinstance(gap, bool) or not isinstance(gap, (int, float))):
        bad("gap_pct", "a number or null")
    em = form.get("expected_move_pct")
    if em is not None and (isinstance(em, bool) or not isinstance(em, (int, float)) or em < 0):
        bad("expected_move_pct", "a number 0 or more, or null")
    mc = form.get("market_cap_b")
    if mc is not None and (isinstance(mc, bool) or not isinstance(mc, (int, float)) or mc <= 0):
        bad("market_cap_b", "a positive number ($ billions) or null")
    if form.get("overnight") is not None:
        errs += overnight.validate(form["overnight"])
    return errs


def read_id(symbol: str, day: date) -> str:
    """A read's id: YYYY-MM-DD/SYMBOL."""
    return f"{day.isoformat()}/{symbol.upper()}"


def path_for(rid: str, root: Path | None = None) -> Path:
    """Where a read is saved; raises ValueError on a malformed id. Windows device names get a trailing
    underscore."""
    day, _, sym = rid.partition("/")
    date.fromisoformat(day)  # ValueError on a bad id
    if not TICKER_RE.fullmatch(sym):  # also keeps '/', '\' and '..' out of the path
        raise ValueError(f"bad read id {rid!r}; it looks like YYYY-MM-DD/SYMBOL")
    head, dot, rest = sym.partition(".")  # Windows reserves CON.A as well as CON
    stem = f"{head}_{dot}{rest}" if head.upper() in RESERVED_NAMES else sym
    return (root or READS) / day / f"{stem}.json"


def _existing(rid: str, root: Path | None = None) -> Path | None:
    """Where read rid is saved: path_for's spelling, or a device-name ticker's plain SYMBOL.json from before the
    underscore (is_file: on Windows that name opens the device, not a file)."""
    p = path_for(rid, root)
    if p.exists():
        return p
    plain = p.with_name(f"{rid.partition('/')[2]}.json")
    return plain if plain != p and plain.is_file() else None


def save(form: dict, day: date | None = None, root: Path | None = None, replace: bool = False,
         now: str | None = None, trend: dict | None = None) -> dict:
    """Validate and store a read. One read per ticker per day; replace=True overwrites it (new news came out),
    keeping a count of revisions. `trend` is the code-measured ATR/ADX (market.trend), stored as the read's `trend`;
    a form's own `trend` is never kept."""
    errs = validate(form)
    if errs:
        raise ValueError("read refused: " + "; ".join(errs))
    day = day or date.today()
    rid = read_id(form["ticker"], day)
    p = path_for(rid, root)
    old = _existing(rid, root)
    revision = 0
    if old:
        if not replace:
            raise ValueError(f"{rid} already has a read; pass --replace if new information changed it")
        revision = json.loads(old.read_text(encoding="utf-8")).get("revision", 0) + 1
    rec = {**{k: v for k, v in form.items() if k != "trend"}, "ticker": form["ticker"].upper(), "id": rid,
           "saved": now or datetime.now().isoformat(timespec="seconds"), "revision": revision,
           "rules": gate.RULES}
    if trend is not None:
        rec["trend"] = trend
    rec["expected_move"] = moves.expected(rec)
    rec["expected_move_pct"] = rec["expected_move"]["pct"]
    paths.ensure(p.parent)
    p.write_text(json.dumps(rec, indent=2), encoding="utf-8")
    if old and old != p:
        old.unlink()  # the plain spelling, replaced: keep one file per read
    return rec


def load(rid: str, root: Path | None = None) -> dict:
    """One saved read by id; raises ValueError when it isn't saved."""
    p = _existing(rid, root)
    if not p:
        raise ValueError(f"no read {rid}; save it first with `fp read add`")
    return json.loads(p.read_text(encoding="utf-8"))


def all_reads(root: Path | None = None, since: str | None = None) -> list[dict]:
    """Every saved read, by day, optionally from `since` (YYYY-MM-DD) on."""
    root = root or READS
    out = []
    for p in sorted(root.glob("*/*.json")) if root.exists() else []:
        if since and p.parent.name < since:
            continue
        out.append(json.loads(p.read_text(encoding="utf-8")))
    return out


SOURCE_PREFIX = "read:"


def cited(source: str) -> str | None:
    """The read id a journal --source cites ("read:YYYY-MM-DD/SYM"), or None."""
    source = (source or "").strip()
    return source[len(SOURCE_PREFIX):] if source.startswith(SOURCE_PREFIX) else None


def trade_pnl(journal: list[dict]) -> dict[str, list[float]]:
    """The P/L of each exit, by the read its trade cited: {read id: [pnl, ...]}. An exit belongs to the latest
    trade in the same symbol at or before it."""
    trades = {}
    for e in journal:
        rid = cited(e.get("source", ""))
        if e.get("action") == "trade" and rid:
            trades[(e["symbol"], e["time"])] = rid
    pnl: dict[str, list[float]] = {}
    for e in journal:
        if e.get("action") != "exit" or e.get("pnl") is None:
            continue
        opened = [(t, rid) for (sym, t), rid in trades.items() if sym == e["symbol"] and t <= e["time"]]
        if opened:
            pnl.setdefault(max(opened)[1], []).append(e["pnl"])
    return pnl


ADX_TRENDING = 25.0  # the usual line: ADX 25 and up reads as a trending stock, under 25 as flat


def adx_bucket(read: dict) -> str:
    """"trending" (ADX 25 and up), "flat" (under 25) or "unknown" (no trend measured on the read)."""
    adx = (read.get("trend") or {}).get("adx14")
    if isinstance(adx, bool) or not isinstance(adx, (int, float)):
        return "unknown"
    return "trending" if adx >= ADX_TRENDING else "flat"


def calibration(reads: list[dict], journal: list[dict], verdict=None) -> dict:
    """Do the reads' scores predict anything? Each read, the gate's verdict on it, and the P/L of trades that cite
    it, grouped by materiality, by gap_fits_news, by catalyst, by the challenge verdict (do "weakened" reads do
    worse than "holds"?), by where the gap formed (by 4 AM ET or in the pre-market), by overnight volume against
    a normal pre-market ("unknown" for reads without overnight data) and by ADX (trending or flat; "unknown" without
    a measured trend). verdict(read) -> bool (the gate)."""
    pnl = trade_pnl(journal)
    rows = [{"id": r["id"], "materiality": r["materiality"], "gap_fits_news": r["gap_fits_news"],
             "catalyst_type": r["catalyst_type"], "challenge": r["challenge"]["verdict"],
             "passed": bool(verdict(r)) if verdict else None,
             "gap_formed": (r.get("overnight") or {}).get("gap_formed") or "unknown",
             "overnight_volume": overnight.volume_bucket((r.get("overnight") or {}).get("overnight_volume_rel")),
             "adx": adx_bucket(r), "pnl": pnl.get(r["id"])} for r in reads]

    def group(key):
        out = {}
        for r in rows:
            g = out.setdefault(str(r[key]), {"reads": 0, "passed": 0, "traded": 0, "wins": 0, "pnl": 0.0})
            g["reads"] += 1
            g["passed"] += bool(r["passed"])
            if r["pnl"]:
                g["traded"] += 1
                g["wins"] += sum(r["pnl"]) > 0
                g["pnl"] = round(g["pnl"] + sum(r["pnl"]), 2)
        return dict(sorted(out.items()))

    return {"reads": len(rows), "passed": sum(bool(r["passed"]) for r in rows),
            "traded": sum(1 for r in rows if r["pnl"]),
            "by_materiality": group("materiality"), "by_gap_fits_news": group("gap_fits_news"),
            "by_catalyst": group("catalyst_type"), "by_challenge": group("challenge"),
            "by_gap_formed": group("gap_formed"),
            "by_overnight_volume": group("overnight_volume"), "by_adx": group("adx")}
