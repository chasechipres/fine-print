"""The win-chance log (paper only): before each shortlisted pick's entry, Claude writes down its chance that the
trade wins, with a one-line reason; once the trade closes, the journal says whether it did. Logging only: the
number never changes the shortlist, the entry, the size or the exits.

    forecast   `fp winprob add SYMBOL --p 0.45 --why "..."`: one per read (read:YYYY-MM-DD/SYMBOL), saved before
               the open, for a read that passes the gate. p is the chance the trade closes with a profit if its
               entry fills
    outcome    from the journal: the `trade` entry that cites the same read, then that symbol's next `exit` with a
               P/L. P/L above 0 is a win (1), anything else a loss (0). No trade entry once the day is over:
               "no_trade" (the entry never filled, or was skipped at the open); a trade with no exit yet: "open"
    brier      the mean of (p - outcome)^2 over the resolved forecasts: 0 is perfect, 0.25 is what always saying
               50% scores, and lower is better
    buckets    forecasts grouped by p (0-0.2, 0.2-0.4, ... 0.8-1.0): how many, the mean p and the actual win rate.
               A calibrated forecaster's win rate matches its mean p in each bucket

Rows go to private/logs/winprob.jsonl; outcomes are worked out from the journal each time, not stored.
"""

import json
from datetime import date, datetime
from pathlib import Path

from . import paths, reads

LOG = paths.LOGS / "winprob.jsonl"
BASELINE = 0.25  # the Brier score of always saying 50%
BUCKETS = [(0.0, 0.2), (0.2, 0.4), (0.4, 0.6), (0.6, 0.8), (0.8, 1.0)]


def load(log: Path = LOG) -> list[dict]:
    """Every logged forecast, oldest first."""
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]


def add(symbol: str, day: date, p: float, why: str, log: Path = LOG, root: Path | None = None,
        now: datetime | None = None) -> dict:
    """Log one forecast. ValueError when p isn't a probability, there's no reason, the read doesn't exist, or the
    read already has a forecast (the first one stands: a forecast is only honest written once)."""
    if isinstance(p, bool) or not 0.0 <= p <= 1.0:
        raise ValueError(f"--p is a probability from 0 to 1 (got {p})")
    if not why.strip():
        raise ValueError("--why needs a one-line reason")
    rid = reads.read_id(symbol, day)
    reads.load(rid, root)  # ValueError when the read hasn't been saved
    if any(r["id"] == rid for r in load(log)):
        raise ValueError(f"{rid} already has a forecast; the first one stands")
    row = {"id": rid, "date": day.isoformat(), "symbol": symbol.upper(), "p": round(p, 3), "why": why.strip(),
           "time": (now or datetime.now()).isoformat(timespec="seconds")}
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")
    return row


def outcome(row: dict, journal: list[dict], today: date | None = None) -> dict:
    """The forecast's result from the journal: won 1/0 with the exit's P/L, or a status with no result."""
    source = f"read:{row['id']}"
    trades = [e for e in journal if e.get("action") == "trade" and e.get("source") == source]
    if not trades:
        over = date.fromisoformat(row["date"]) < (today or date.today())
        return {"status": "no_trade" if over else "pending"}
    entered = trades[0]
    exits = [e for e in journal if e.get("action") == "exit" and e.get("symbol") == entered["symbol"]
             and e["time"] >= entered["time"] and e.get("pnl") is not None]
    if not exits:
        return {"status": "open"}
    pnl = exits[0]["pnl"]
    return {"status": "closed", "won": 1 if pnl > 0 else 0, "pnl": pnl}


def brier(pairs: list[tuple[float, int]]) -> float | None:
    """The Brier score of (forecast, won) pairs: the mean squared error, lower is better; None with no pairs."""
    return round(sum((p - won) ** 2 for p, won in pairs) / len(pairs), 4) if pairs else None


def summary(rows: list[dict], journal: list[dict], today: date | None = None) -> dict:
    """Forecasts joined to their outcomes: counts by status, the Brier score against the coin-flip baseline, and
    the calibration table by bucket."""
    forecasts = [{**r, **outcome(r, journal, today)} for r in rows]
    closed = [f for f in forecasts if f["status"] == "closed"]
    pairs = [(f["p"], f["won"]) for f in closed]
    buckets = []
    for lo, hi in BUCKETS:
        inside = [(p, won) for p, won in pairs if lo <= p < hi or (hi == 1.0 and p == 1.0)]
        buckets.append({"bucket": f"{lo:.1f}-{hi:.1f}", "n": len(inside),
                        "mean_p": round(sum(p for p, _ in inside) / len(inside), 3) if inside else None,
                        "win_rate": round(sum(w for _, w in inside) / len(inside), 3) if inside else None})
    counts = {s: sum(f["status"] == s for f in forecasts) for s in ("closed", "open", "no_trade", "pending")}
    return {"forecasts": len(forecasts), **counts,
            "mean_p": round(sum(p for p, _ in pairs) / len(pairs), 3) if pairs else None,
            "win_rate": round(sum(w for _, w in pairs) / len(pairs), 3) if pairs else None,
            "brier": brier(pairs), "baseline": BASELINE, "buckets": buckets, "rows": forecasts}
