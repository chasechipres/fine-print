"""Pre-trade checklist: every mechanical entry rule from CLAUDE.md, checked before `plan add`.

`fp preflight` prints one line per check and exits 1 if any fails. The read behind the trade must be saved today
and pass its strategy's gate; the rest are the account-level rules (blocked symbols, reward:risk, earnings, open
risk, sector, revenge trades, the daily count). It doesn't place anything; it makes sure no rule is skipped.
"""

from dataclasses import dataclass
from datetime import date

from . import exits, gate, reads

MAX_OPEN_AT_RISK = 5      # open positions whose stop is still below breakeven
MAX_PER_SECTOR = 2        # open positions in one sector
REVENGE_DAYS = 2          # trading days after a losing exit
EARNINGS_SOON_DAYS = 3    # trading days: no entry with the next report this close


@dataclass
class Candidate:
    """One proposed entry: the levels on the stock and the read it cites."""
    symbol: str
    price: float          # the entry: the breakout's trigger price
    stop: float
    target: float
    source: str           # "read:YYYY-MM-DD/SYMBOL"
    strategy: str = "inplay-long"
    direction: str = "bullish"
    new_setup: bool = False


@dataclass
class Context:
    """What the checks need to know about the account today; the lookups can be swapped in tests."""
    today: date
    blocks: dict[str, str]
    plans: list[dict]                 # open plans
    journal: list[dict]
    opened_today: int                 # opening orders in today's ledger
    max_new_per_day: int
    load_read: object = reads.load    # read id -> read
    earnings: object = None           # symbol -> date | None
    sector: object = None             # symbol -> str | None


def _days_ago(d: date, today: date) -> int:
    return exits.trading_days_until(today, d) if d <= today else 0


def at_risk(plan: dict) -> bool:
    """A position that can still lose: its stop hasn't reached breakeven."""
    entry = plan.get("price")
    if entry is None:
        return True
    return plan["stop"] < entry if plan["direction"] == "bullish" else plan["stop"] > entry


def read_checks(c: Candidate, ctx: Context) -> list[tuple[str, bool, str]]:
    """The read checks: `source` cites today's saved read for this symbol, and the read passes its gate."""
    rid = reads.cited(c.source)
    if not rid:
        return [("read", False, "--source must cite a saved read: read:YYYY-MM-DD/SYMBOL")]
    try:
        r = ctx.load_read(rid)
    except ValueError as e:
        return [("read", False, str(e))]
    sym = c.symbol.upper()
    if r["ticker"] != sym or rid[:10] != ctx.today.isoformat():
        return [("read", False, f"{rid} isn't today's read for {sym}")]
    try:
        failed = [g["check"] for g in gate.evaluate(r, c.strategy) if not g["ok"]]
    except ValueError as e:  # an unknown strategy
        return [("read", True, rid), ("gate", False, str(e))]
    return [("read", True, f"{rid} (revision {r.get('revision', 0)})"),
            ("gate", not failed, f"{c.strategy}: " + (f"fails {', '.join(failed)}" if failed else "passes"))]


def evaluate(c: Candidate, ctx: Context) -> list[dict]:
    """Every pre-trade check for one candidate, one dict per check; any failure means no trade."""
    checks = []

    def add(name, ok, detail):
        checks.append({"check": name, "ok": ok, "detail": detail})

    sym = c.symbol.upper()
    add("blocked", sym not in ctx.blocks, f"{sym}: {ctx.blocks[sym]}" if sym in ctx.blocks else "not blocked")
    for ch in read_checks(c, ctx):
        add(*ch)

    try:
        rr = exits.reward_risk(c.direction, c.price, c.stop, c.target)
        add("reward_risk", rr >= exits.MIN_REWARD_RISK, f"{rr} (min {exits.MIN_REWARD_RISK})")
    except ValueError as e:
        add("reward_risk", False, str(e))

    er = ctx.earnings(sym) if ctx.earnings else None
    soon = er is not None and ctx.today < er and exits.trading_days_until(er, ctx.today) <= EARNINGS_SOON_DAYS
    add("earnings", not soon, f"next earnings {er}")

    risky = [p["symbol"] for p in ctx.plans if at_risk(p)]
    add("open_risk", len(risky) < MAX_OPEN_AT_RISK,
        f"{len(risky)} open positions still at risk (max {MAX_OPEN_AT_RISK}): {', '.join(risky) or 'none'}")

    if ctx.sector:
        mine = ctx.sector(sym)
        same = [p["symbol"] for p in ctx.plans if mine and ctx.sector(p.get("underlying") or p["symbol"]) == mine]
        add("sector", len(same) < MAX_PER_SECTOR,
            f"{mine or 'unknown sector'}: {len(same)} open ({', '.join(same) or 'none'}), max {MAX_PER_SECTOR}")

    losses = [e for e in ctx.journal if e["symbol"] == sym and e["action"] == "exit" and (e.get("pnl") or 0) < 0
              and _days_ago(date.fromisoformat(e["time"][:10]), ctx.today) <= REVENGE_DAYS]
    add("revenge", not losses or c.new_setup,
        f"losing exit {losses[-1]['time'][:10]}" + (" (new catalyst)" if losses and c.new_setup else "")
        if losses else "no recent losing exit")

    add("daily_count", ctx.opened_today < ctx.max_new_per_day,
        f"{ctx.opened_today} opened today (max {ctx.max_new_per_day})")
    return checks
