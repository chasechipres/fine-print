"""The setup drawdown stop (paper only): a setup stops taking entries once its paper drawdown goes deeper than
anything seen in its test or replay data.

    setup      a thesis tag ("[inplay] ..." is the inplay setup). An entry's setups come from its open plan's thesis;
               an untagged plan has none, and this stop doesn't apply to it
    drawdown   the setup's realized paper P/L (journal exits, paper only, matched to their trade entries the way the
               track record does), as a running total from the paper account's start, or from the setup's last
               revive: how far the total is below its best so far, in % of the paper account's starting cash
    limit      the deepest drawdown the setup's test or replay showed, from [setup_test_drawdown] in
               guardrails.toml (inplay = 8.0); with none recorded, max_setup_drawdown_pct (0 turns the stop off)

The stop trips when the drawdown is deeper than the limit (a test's worst is allowed, anything past it isn't). It
writes a "retired" row to the graveyard, so the setup stays stopped, and everything after says why, until the owner
runs `fp graveyard revive`. Exits are never blocked.
"""

from . import exits, graveyard, record

DEFAULT_PCT = 15.0  # three full-risk losses in a row at sizing's 5% a trade, when no test drawdown is recorded


def entry_setups(symbol: str, plans: list[dict] | None = None) -> list[str]:
    """The setups (thesis tags) of the symbol's open entry plan, or [] when it has none or it's untagged."""
    plans = exits.load() if plans is None else plans
    for p in exits.open_plans(plans):
        if p["symbol"] == symbol.upper() and not p.get("existing"):
            return [graveyard.name(t) for t in record.tags(p)]
    return []


def limit(cfg: dict, setup: str) -> tuple[float, str]:
    """(limit %, where it came from) for a setup: its test's deepest drawdown, else the fallback limit."""
    tests = {graveyard.name(k): v for k, v in (cfg.get("setup_test_drawdown") or {}).items()}
    if setup in tests:
        return float(tests[setup]), "its test's deepest drawdown ([setup_test_drawdown])"
    return float(cfg["limits"].get("max_setup_drawdown_pct", DEFAULT_PCT)), "max_setup_drawdown_pct (no test recorded)"


def drawdown(setup: str, journal: list[dict], starting_cash: float, since: str) -> dict:
    """The setup's paper drawdown now: closed trades since `since` (ISO time), their P/L, and how far the running
    total is below its best, in dollars and in % of the starting cash."""
    total = best = 0.0
    trades = 0
    for e in journal:
        if e.get("action") != "exit" or e.get("pnl") is None or not e.get("paper") or e["time"] < since:
            continue
        if setup not in [graveyard.name(t) for t in record.tags(record._entry_trade(e, journal))]:
            continue
        trades += 1
        total += e["pnl"]
        best = max(best, total)
    dd = best - total
    return {"setup": setup, "trades": trades, "pnl": round(total, 2), "drawdown_usd": round(dd, 2),
            "drawdown_pct": round(dd / starting_cash * 100, 2) if starting_cash else 0.0}


def status(setup: str, cfg: dict, journal: list[dict], rows: list[dict], starting_cash: float,
           started: str) -> dict:
    """Where one setup stands: buried or not, its drawdown since the start (or its last revive), and its limit."""
    since = max(started, graveyard.revived_at(setup, rows) or "")
    lim, source = limit(cfg, setup)
    dd = drawdown(setup, journal, starting_cash, since)
    row = graveyard.buried(setup, rows)
    return {**dd, "since": since, "limit_pct": lim, "limit_from": source, "buried": row,
            "tripped": bool(lim) and dd["drawdown_pct"] > lim}


def check(setups: list[str], cfg: dict, journal: list[dict], rows: list[dict], starting_cash: float,
          started: str) -> tuple[bool, str, dict | None]:
    """(ok, reason, retire) for a paper entry in these setups. retire is the graveyard row to write when the stop
    has just tripped (None when the setup was already buried, or nothing tripped)."""
    for s in setups:
        st = status(s, cfg, journal, rows, starting_cash, started)
        if row := st["buried"]:
            return False, (f"setup {s} is {row['kind']} in the graveyard ({row['time'][:10]}, {row['rule']}: "
                           f"{row['reason']}); the owner revives it with `fp graveyard revive {s}`"), None
        if st["tripped"]:
            why = (f"paper drawdown {st['drawdown_pct']:g}% (${st['drawdown_usd']:,.2f} over {st['trades']} trades) is "
                   f"deeper than {st['limit_pct']:g}%, {st['limit_from']}")
            retire = {"setup": s, "kind": "retired", "rule": "setup drawdown stop", "reason": why}
            return False, f"setup drawdown stop: {s} retired, {why}; exits only", retire
    return True, "ok", None


def check_symbol(symbol: str, state: dict, cfg: dict, now: str) -> tuple[bool, str]:
    """The paper account's check for a new entry in `symbol`: reads the plans, the journal and the graveyard, and
    writes the retired row when the stop trips."""
    setups = entry_setups(symbol)
    if not setups:
        return True, "ok"
    ok, reason, retire = check(setups, cfg, record.load(), graveyard.load(), state["starting_cash"],
                               state["started"])
    if retire:
        graveyard.add(retire["setup"], "retired", retire["rule"], retire["reason"])
    return ok, reason
