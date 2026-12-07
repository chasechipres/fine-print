"""Overnight data for a read: did the gap form by 4 AM ET or in the morning pre-market, and how much traded in the
overnight session? Measurement only: the gate doesn't read these fields (yet); `fp calibrate` groups by them.

NYSE Arca and Nasdaq trade 23/5 from 2026-12-06: an overnight session 21:00-04:00 ET (limit orders only; its trades
don't set the official close). The strategy still trades only the regular session (guardrails.window); this records
where each gap came from so calibration can tell whether overnight-formed gaps behave differently.

`fp overnight SYMBOL --price PX --gap-pct G` prints an "overnight" object to put in the read:

    gap_at_4am_pct        the gap at 4:00 ET (the last trade after the previous close and before 4:00), % from the
                          official 4 PM close; null without trades after the close
    overnight_share       gap_at_4am_pct / gap_pct: the share of the scan's gap already there by 4:00 (can be < 0 or
                          > 1 when the price reversed); null when either is unknown or the gap is ~0
    gap_formed            "overnight" when overnight_share >= FORMED_SHARE, else "premarket"; null when unknown
    overnight_volume      shares traded 21:00-04:00 ET the night before; null when the feed has no overnight bars
                          (no 23/5 data, or no trades: the two look the same)
    premarket_volume_avg  average 04:00-09:00 ET volume over the last BASELINE_DAYS sessions before the read's day
    overnight_volume_rel  overnight_volume / premarket_volume_avg (whole sessions, not per hour: 7 hours vs 5)
    source                where the bars came from ("alpaca", "yahoo") or null; "yahoo" has no overnight bars

The previous close is the scan's: price / (1 + gap_pct / 100), so the gap stays measured from the official 4 PM
close (the scan's changeFromCloseAllDayRatio).
"""

from datetime import date, datetime, time, timedelta

FORMED_SHARE = 0.5      # at least half the gap there by 4:00 ET: formed overnight
BASELINE_DAYS = 10      # sessions in the normal pre-market volume
OVERNIGHT = (time(21, 0), time(4, 0))   # ET, the evening before to the read's day
PREMARKET = (time(4, 0), time(9, 0))    # ET, up to the 9:00 scan
REGULAR = (time(9, 30), time(16, 0))
FIELDS = ("gap_at_4am_pct", "overnight_share", "gap_formed", "overnight_volume", "premarket_volume_avg",
          "overnight_volume_rel", "source")
FORMED = ("overnight", "premarket")


def _at(day: date, t: time, tz) -> datetime:
    return datetime.combine(day, t, tzinfo=tz)


def measure(bars: list[dict], day: date, price: float, gap_pct: float, source: str | None = None) -> dict:
    """The overnight fields from intraday bars ({"start": ET datetime, "close", "volume"}, in any order) covering
    the sessions before `day` through its pre-market."""
    out = dict.fromkeys(FIELDS)
    out["source"] = source if bars else None
    if not bars:
        return out
    tz = bars[0]["start"].tzinfo
    bars = sorted(bars, key=lambda b: b["start"])
    four = _at(day, PREMARKET[0], tz)
    prev_close = price / (1 + gap_pct / 100)

    # The gap at 4:00: the last trade after the previous regular session's close.
    before = [b for b in bars if b["start"] < four]
    regular = [b for b in before if REGULAR[0] <= b["start"].time() < REGULAR[1]]
    after = [b for b in before if regular and b["start"] >= _at(regular[-1]["start"].date(), REGULAR[1], tz)]
    if after:
        out["gap_at_4am_pct"] = round((after[-1]["close"] / prev_close - 1) * 100, 2)
        if abs(gap_pct) >= 0.01:
            share = out["gap_at_4am_pct"] / gap_pct
            out["overnight_share"] = round(share, 3)
            out["gap_formed"] = FORMED[0] if share >= FORMED_SHARE else FORMED[1]

    night = [b for b in bars if _at(day - timedelta(days=1), OVERNIGHT[0], tz) <= b["start"] < four]
    if night:
        out["overnight_volume"] = round(sum(b["volume"] for b in night))

    pre: dict[date, float] = {}
    for b in bars:
        if b["start"].date() < day and PREMARKET[0] <= b["start"].time() < PREMARKET[1]:
            pre[b["start"].date()] = pre.get(b["start"].date(), 0) + b["volume"]
    recent = [pre[d] for d in sorted(pre)[-BASELINE_DAYS:]]
    if recent:
        out["premarket_volume_avg"] = round(sum(recent) / len(recent))
    if out["overnight_volume"] is not None and out["premarket_volume_avg"]:
        out["overnight_volume_rel"] = round(out["overnight_volume"] / out["premarket_volume_avg"], 2)
    return out


def fetch(symbol: str, day: date, now: datetime | None = None) -> tuple[list[dict], str | None]:
    """5-minute bars from BASELINE_DAYS sessions back to `day`'s 9:00 ET, every session included: Alpaca's
    consolidated feed when its keys are set (overnight bars when the feed carries them), else Yahoo (pre-market and
    after-hours, no overnight). ([], None) when neither answers."""
    from . import market

    try:
        rows = market.alpaca_bars(symbol, day - timedelta(days=BASELINE_DAYS + 6), day, PREMARKET[1], now=now)
        if rows:
            return rows, "alpaca"
    except Exception:
        pass
    rows = market.yahoo_prepost_bars(symbol, day - timedelta(days=BASELINE_DAYS + 6), day)
    rows = [b for b in rows if b["start"] < _at(day, PREMARKET[1], b["start"].tzinfo)]
    return (rows, "yahoo") if rows else ([], None)


def validate(o) -> list[str]:
    """Problems with a read's "overnight" object, or []."""
    if not isinstance(o, dict):
        return ['overnight: an object from `fp overnight` (got {!r})'.format(o)]
    errs = []
    for k in FIELDS:
        v = o.get(k)
        if k == "gap_formed":
            ok = v in (*FORMED, None)
        elif k == "source":
            ok = v is None or isinstance(v, str)
        else:
            ok = v is None or (isinstance(v, (int, float)) and not isinstance(v, bool))
        if not ok:
            errs.append(f"overnight.{k}: bad value {v!r}")
    errs += [f"overnight: unknown field {k}" for k in o if k not in FIELDS]
    return errs


def volume_bucket(rel) -> str:
    """Calibration's overnight volume group: overnight volume against a normal pre-market."""
    if rel is None:
        return "unknown"
    return "<0.5x" if rel < 0.5 else "0.5-2x" if rel < 2 else ">=2x"
