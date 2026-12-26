"""Entry rules: does a catalyst read pass a strategy, and where does the opening-range trade go?

`fp gate SYMBOL` runs a saved read (reads.py) through a strategy's rules and prints one line per rule; any FAIL
means no trade. The rules are written down here before the test and change only at a weekly review, never in the
middle of a cycle.

Strategies:
    inplay-long   a stock in play gapping up on real, new, material news the gap doesn't already price in.
                  Materiality 4 or more, or 3 or more on the earnings path (an earnings read with a gap of
                  EARNINGS_MIN_GAP_PCT or more); every other check is the same on both. The challenge pass
                  blocks a read it breaks; a "weakened" verdict is kept for calibration and doesn't lower the
                  score (it took a point off until 2026-12-19 and lowered every long-catalyst 4 since Dec 2).
                  The large-cap path: a stock worth LARGE_CAP_MIN_USD_B ($ billions) or more, by the read's
                  market_cap_b, is in play from a gap of LARGE_CAP_MIN_GAP_PCT: big companies move less on the
                  same news, and their options are the liquid ones. Every other check still applies.

`orb()` turns the opening range (the first ORB_MINUTES of the session) into the order: a buy stop-limit just above
the range's high, a stop at its low and a target at TARGET_R times the risk, sized by sizing.shares. The strategy now
trades options only, so the cycle uses these levels on the stock and ignores the share size: an option can't rest a
stop order on the stock, so the entry happens when the stock trades through the trigger, and options.py sizes it.
"""

import math

from . import exits, sizing

RULES = "2026-12-21"       # the first session the inplay-long rules below were in force; change it with any of them
ORB_MINUTES = 5
ENTRY_CUTOFF = "10:30"     # ET: an entry that hasn't triggered by now is cancelled
SAME_DAY_EXIT = "15:50"    # ET: an [inplay] position is sold by now, whatever the P/L
TARGET_R = 2.0             # target = entry + TARGET_R x (entry - stop)
LIMIT_SLACK = 0.1          # the stop-limit's limit sits this share of the range above its trigger
MIN_CONFIDENCE = 0.5
MIN_MATERIALITY = 4
MIN_GAP_PCT = 4.0          # what makes a stock "in play"; the scan uses the same floor
LONG_CATALYSTS = ("earnings", "guidance", "contract", "fda", "product")
# The earnings path: an earnings read passes at a lower materiality when the gap is big. Every other check still
# applies, so it also needs gap_fits_news under or fits and an operational or mixed beat.
EARNINGS_MIN_MATERIALITY = 3
EARNINGS_MIN_GAP_PCT = 8.0
LARGE_CAP_MIN_USD_B = 10.0
LARGE_CAP_MIN_GAP_PCT = 2.0


def materiality(read: dict) -> int:
    """The score the gate uses: the read's own. A "weakened" challenge no longer takes a point off (the rubric
    already asks for a quote behind a 4); "broken" fails the challenge check instead."""
    return read["materiality"]


def earnings_path(read: dict) -> bool:
    """An earnings read whose gap is big enough for the lower materiality floor."""
    gap = read.get("gap_pct")
    return read["catalyst_type"] == "earnings" and gap is not None and gap >= EARNINGS_MIN_GAP_PCT


def large_cap(read: dict) -> bool:
    """Whether the read's market cap puts it on the large-cap path."""
    cap = read.get("market_cap_b")
    return cap is not None and cap >= LARGE_CAP_MIN_USD_B


def min_gap(read: dict) -> float:
    """The gap floor that applies to this read: lower for a large cap."""
    return LARGE_CAP_MIN_GAP_PCT if large_cap(read) else MIN_GAP_PCT


def min_materiality(read: dict) -> int:
    """The materiality floor that applies to this read: lower on the earnings path."""
    return EARNINGS_MIN_MATERIALITY if earnings_path(read) else MIN_MATERIALITY


def inplay_long(read: dict) -> list[tuple[str, bool, str]]:
    """The inplay-long rules for one read, as (check, passed, detail) rows; any failure means no trade."""
    cat = read["catalyst_type"]
    floor = min_materiality(read)
    path = f"; earnings path: gap {EARNINGS_MIN_GAP_PCT:g}% or more" if earnings_path(read) else ""
    checks = [
        ("catalyst", cat in LONG_CATALYSTS, f"{cat} (needs one of {', '.join(LONG_CATALYSTS)})"),
        ("new", read["is_new"] is True, "new information" if read["is_new"] else "a rehash of older news"),
        ("materiality", materiality(read) >= floor,
         f"{materiality(read)} (min {floor}{path})"),
        ("gap_fits_news", read["gap_fits_news"] in ("under", "fits"),
         f"{read['gap_fits_news']} (a gap bigger than the news has little left)"),
        ("red_flags", not read["red_flags"], ", ".join(read["red_flags"]) or "none"),
        ("confidence", read["confidence"] >= MIN_CONFIDENCE, f"{read['confidence']} (min {MIN_CONFIDENCE})"),
        ("challenge", read["challenge"]["verdict"] != "broken", read["challenge"]["verdict"]),
    ]
    if cat == "contract":
        checks.append(("dollar_size", read["dollar_size_stated"] is True,
                       "a dollar figure is given" if read["dollar_size_stated"] else "no dollar figure"))
    if cat == "earnings":
        checks.append(("beat_quality", read["quality"] in ("operational", "mixed"), str(read["quality"])))
    gap = read.get("gap_pct")
    floor = min_gap(read)
    why = (f"a large cap (${read['market_cap_b']:g}B) needs a gap up of {floor:g}% or more" if large_cap(read)
           else f"an in-play long needs a gap up of {floor:g}% or more")
    checks.append(("gap_up", gap is not None and gap >= floor,
                   f"{gap:+.1f}% ({why})" if gap is not None else "gap_pct missing from the read"))
    return checks


STRATEGIES = {"inplay-long": inplay_long}


def evaluate(read: dict, strategy: str = "inplay-long") -> list[dict]:
    """Run a read through a named strategy's rules: one dict per check, with ok and a detail."""
    if strategy not in STRATEGIES:
        raise ValueError(f"unknown strategy {strategy}; one of {', '.join(STRATEGIES)}")
    return [{"check": n, "ok": ok, "detail": d} for n, ok, d in STRATEGIES[strategy](read)]


def passes(read: dict, strategy: str = "inplay-long") -> bool:
    """Whether a read passes every check of a strategy."""
    return all(c["ok"] for c in evaluate(read, strategy))


def orb(high: float, low: float, account: float | None = None, pct: float = sizing.SHARE_RISK_PCT,
        max_cost: float | None = None) -> dict:
    """The opening-range breakout order for a range from low to high. Prices round to the cent; the stop-limit's
    limit is the worst fill, so risk and size are counted from it, and it never goes past the price where
    reward:risk falls below exits.MIN_REWARD_RISK (on a narrow range the slack alone would)."""
    if not 0 < low < high:
        raise ValueError(f"the range needs 0 < low < high (got {low} - {high})")
    rng = high - low
    trigger = round(high + 0.01, 2)
    target = round(trigger + TARGET_R * (trigger - low), 2)
    min_rr = exits.MIN_REWARD_RISK
    cap = math.floor((target + min_rr * low) / (1 + min_rr) * 100 + 1e-9) / 100
    limit = min(round(trigger + max(LIMIT_SLACK * rng, 0.01), 2), cap)
    if limit < trigger:
        raise ValueError(f"no limit at or above the trigger {trigger} keeps reward:risk at {min_rr}")
    out = {"entry_stop": trigger, "entry_limit": limit, "stop": round(low, 2), "target": target,
           "reward_risk_at_limit": round((target - limit) / (limit - low), 2), "cancel_by_et": ENTRY_CUTOFF}
    if account is not None:
        out["size"] = sizing.shares(account, limit, low, pct, max_cost=max_cost)
    return out
