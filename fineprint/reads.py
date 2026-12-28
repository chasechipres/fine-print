"""Catalyst reads: the fixed form the reader agent fills for each stock, saved before any decision.

A read records what the news and filings say about one stock on one day, in fixed fields with the quotes behind them.
Reads live in private/reads/YYYY-MM-DD/SYMBOL.json (synced), and a read's id is "YYYY-MM-DD/SYMBOL": decisions and
journal entries point at it, so `fp summary` can later check whether its scores predicted anything. A ticker that
is a Windows device name (CON, NUL, COM1, ...) is saved as CON_.json so the folder checks out on Windows; its id stays
YYYY-MM-DD/CON, and lookups also find a CON.json saved before the rename.

Form fields (all required; null where the source doesn't say):
    ticker              the symbol
    catalyst_type       one of CATALYSTS ("none_found" when nothing explains the move)
    is_new              the information is public for the first time (not a rehash of older news)
    materiality         1-5: 1 noise, 2 minor, 3 real but small, 4 changes the outlook, 5 changes the company
    dollar_size_usd     what a contract, deal, order or buyback is worth in dollars, as the source states it
    guidance_change_pct guidance raised (+) or cut (-) in %, or null when guidance isn't changed or stated
    guidance_before     what the company had guided to before, in the source's words
    timing              "scheduled" (a report or a decision with a known date) or "surprise"
    other_party         the customer, partner, buyer or regulator by name
    quality             "operational", "one_time" or "mixed": where a beat came from (null when not earnings)
    gap_fits_news       "under", "fits" or "over": is the move so far smaller, about right or bigger than the news?
    red_flags           any of RED_FLAGS
    quotes              exact sentences from the sources behind the fields (none needed for "none_found")
    sources             links or filing ids the quotes come from
    confidence          0-1: how sure the read is
Optional: first_session (YYYY-MM-DD, the first trading day that could react to the news; without it, the read's day),
summary (one line), and challenge ({"verdict": "holds" | "weakened" | "broken", "notes": "..."}, on reads from before the
decider agent). Older reads also have dollar_size_stated, gap_pct and market_cap_b: code measures the last two (`facts`).

Code adds `unconfirmed`, the quotes it couldn't find in the sources and why, and `kept`, each source's fingerprint (news.check).

The decider agent never sees the reader's opinions (OPINIONS), only its facts. Code stamps each read with `rules` (RULES), so
a result can be split by it. Reads from before 2026-12-26 have none.
"""

import json
import re
from datetime import date, datetime
from pathlib import Path

from . import paths

READS = paths.READS
TICKER_RE = re.compile(r"[A-Z0-9][A-Z0-9-]*(\.[A-Z0-9-]+)?")  # BRK.B, BF-B; no path separators or '..'
# Names Windows reserves for devices, with or without an extension: a file named CON.json can't be checked out there.
RESERVED_NAMES = frozenset({"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
                            *(f"LPT{i}" for i in range(1, 10))})
CATALYSTS = ("earnings", "guidance", "contract", "fda", "product", "analyst", "m&a", "offering", "legal",
             "management", "macro", "none_found")
FIT = ("under", "fits", "over")
QUALITY = ("operational", "one_time", "mixed")
TIMING = ("scheduled", "surprise")
VERDICTS = ("holds", "weakened", "broken")
RED_FLAGS = ("dilution", "pending_offering", "going_concern", "reverse_split", "delisting", "halt", "short_report",
             "earnings_in_window", "stale_news", "promotion")
REQUIRED = ("ticker", "catalyst_type", "is_new", "materiality", "dollar_size_usd", "guidance_change_pct",
            "guidance_before", "timing", "other_party", "quality", "gap_fits_news", "red_flags", "quotes", "sources", "confidence")
OPINIONS = ("materiality", "gap_fits_news", "confidence", "challenge", "summary")
# The version of what the agents are asked and shown. Raise it with any change to that (their instructions, the read form,
# the facts): `fp summary` scores only the current version, so the count to MIN_BUYS starts again.
RULES = "fine-print-3"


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
    d = form["dollar_size_usd"]
    if d is not None and (isinstance(d, bool) or not isinstance(d, (int, float)) or d <= 0):
        bad("dollar_size_usd", "dollars as a plain number (40000000), or null")
    for field in ("guidance_before", "other_party"):
        if form[field] is not None and (not isinstance(form[field], str) or not form[field].strip()):
            bad(field, "a few words, or null")
    if form["timing"] not in (*TIMING, None):
        bad("timing", f"one of {', '.join(TIMING)} or null")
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
    ch = form.get("challenge")
    if ch is not None and (not isinstance(ch, dict) or ch.get("verdict") not in VERDICTS or not str(ch.get("notes", "")).strip()):
        bad("challenge", f'{{"verdict": one of {", ".join(VERDICTS)}, "notes": "the strongest case against"}}')
    if (first := form.get("first_session")) is not None:
        try:
            date.fromisoformat(first)
        except (TypeError, ValueError):
            bad("first_session", "a day, YYYY-MM-DD, or null")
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
         now: str | None = None, check=None) -> dict:
    """Validate and store a read. One read per ticker per day; replace=True overwrites it (new news came out),
    keeping a count of revisions. check: news.check, which looks for the quotes in the sources."""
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
    rec = {**form, **(check(form) if check else {}), "ticker": form["ticker"].upper(), "id": rid,
           "saved": now or datetime.now().isoformat(timespec="seconds"), "revision": revision,
           "rules": RULES}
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


def latest(symbol: str, root: Path | None = None) -> str:
    """The id of a stock's newest read; raises ValueError when it has none."""
    ids = [d.name + "/" + symbol.upper() for d in (root or READS).glob("*-*-*")]
    if not (saved := [i for i in ids if _existing(i, root)]):
        raise ValueError(f"no read of {symbol.upper()}; save one with `fp read add`")
    return max(saved)


def all_reads(root: Path | None = None, since: str | None = None) -> list[dict]:
    """Every saved read, by day, optionally from `since` (YYYY-MM-DD) on."""
    root = root or READS
    out = []
    for p in sorted(root.glob("*/*.json")) if root.exists() else []:
        if since and p.parent.name < since:
            continue
        out.append(json.loads(p.read_text(encoding="utf-8")))
    return out
