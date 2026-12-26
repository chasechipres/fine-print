"""The read's expected move: how far the stock should go by the exit if the trade works. Code sets it, from the stock's
own normal day and what the read says about the news; `fp opt` sets it against the move the option price implies.

    normal    ATR(14) as % of the close, from the daily bars before the read's day (market.trend, saved on every read),
              divided by RANGE_TO_MOVE. ATR measures a day from its low to its high; an option's implied move is one
              standard deviation. For a price that wanders at random the first is about 1.6 times the second, so without
              the division every ordinary stock would seem to beat its options
    multiple  how many normal days the news is worth from here, in half steps: 1, plus a half when the gap is smaller
              than the news (`under`) and a half when the news changes the company (materiality 5); less a half when the
              gap is already bigger than the news (`over`) and a half when the news is minor (materiality 1-2). A
              "weakened" challenge doesn't lower it, as in the gate
    expected  normal x multiple

No news found, or no ATR (a new listing, or the lookup failed): no expected move, and `fp opt` trades nothing.

It is how far a trade that works goes, not what the average trade earns: a breakout that fails still loses to its stop.
The half steps are a starting point, not a measured result. `fp outcomes --summary` compares them with what the stocks
did.

Until this rule Claude wrote the number itself, told to start from "a couple of percent": 17 reads in December had one,
from 0 to 2%, on stocks whose normal day was up to twice that.
"""

RANGE_TO_MOVE = 1.6  # a random walk's mean daily range over its daily standard deviation: sqrt(8 / pi)
STEP = 0.5
MINOR, COMPANY_CHANGING = 2, 5  # materiality


def multiple(read: dict) -> float:
    """How many normal days' moves the news is worth."""
    up = (read["gap_fits_news"] == "under") + (read["materiality"] >= COMPANY_CHANGING)
    down = (read["gap_fits_news"] == "over") + (read["materiality"] <= MINOR)
    return 1 + STEP * (up - down)


def expected(read: dict) -> dict:
    """{"pct", "normal_pct", "multiple"} for a read with its trend measured, or {"pct": None, "missing": why}."""
    if read["catalyst_type"] == "none_found":
        return {"pct": None, "missing": "no news found"}
    trend = read.get("trend") or {}
    atr = trend.get("atr_pct")
    if not atr:
        return {"pct": None, "missing": f"no ATR: {trend.get('missing', 'not measured')}"}
    normal, times = atr / RANGE_TO_MOVE, multiple(read)
    return {"pct": round(normal * times, 2), "normal_pct": round(normal, 2), "multiple": times}
