"""The quant checks (read-only): five tests a setup's paper record has to pass before its result counts as more than
luck. It reads the journal, the graveyard and the shadow-test logs, and writes nothing; it changes no trade, size,
limit or schedule.

Every number is in R: a closed trade's P/L per $1 of premium (the journal's `pnl_pct` / 100), which is the most a
long call or a debit spread can lose. A setup is a thesis tag ("[inplay] ..."); `all` is every closed paper trade.

    luck     rank the setup's total R among RUNS simulated traders with no edge and the same per-trade volatility
             (each one's total over the same number of trades); pass above the 95th percentile
    tries    the bar the best of N no-edge ideas reaches 95% of the time, Phi^-1(0.95^(1/N)), where N counts every
             idea tested: graveyard setups, tagged paper setups, shadow tests with a log, plus --extra-tries; pass
             if the setup's t-stat beats it
    edge     win rate, average win, average loss, and the edge per trade after costs. Paper fills already pay the
             spread on market and stop exits, but a limit entry can fill at the mid, which real fills often don't;
             --cost-pct adds an assumed round-trip cost on the premium (fees plus that half-spread), COST_PCT by
             default. Pass if the edge after costs is above 0
    size     RUNS runs of TRADES trades drawn from the setup's own R after costs, at 1%, 2% and 5% of the account
             risked a trade: the median end multiple and the 95% worst drawdown. Pass if, at the bot's risk
             (sizing.OPTION_RISK_PCT), that drawdown stays inside the drawdown pause (max_drawdown_pct)
    sealed   forward paper trades only, never replays of past days: a model reading old days may remember how they
             ended, so a replay looks better than the future will. fine-print's rules were built on replays, so its
             paper record is the sealed data. Pass if the paper total is above 0 and has the same sign as the
             earlier test result (--before SETUP=VALUE); with none given, only the paper sign is checked

A setup with fewer than MIN_TRADES closed trades shows its numbers but no pass: "too few". Fixed seeds, so the same
data gives the same report.

--by-trend adds a breakdown, not a check: every closed trade grouped by the trend measured on the read it cited
(reads.py's `trend`): ADX 25 and up ("trending") against under 25 ("flat"), and ATR as % of the price (how much the
stock normally moves a day, the input a volatility-based size would use). Trades whose read has no trend are
"unknown". Counts until the groups are big enough; it proposes nothing.

Shadow trades (`fp shadow`: five simulated buys at the open a day, logged to private/logs/shadow.jsonl) get their
own section, kept apart from the paper trades above: they're in stock R (the opening range's width), not R on an
option's premium, and no order was placed. It shows every shadow trade and the split between picks whose read
passed the gate and picks it rejected, each with trades, win rate, mean R after slippage and the t-stat, and no
pass before MIN_TRADES. It's in no check above.
"""

import math
import random
import statistics
from itertools import accumulate
from statistics import NormalDist

from . import graveyard, reads, record, sizing

RUNS = 10_000
TRADES = 1_000
RISKS = (1.0, 2.0, 5.0)
COST_PCT = 3.0       # assumed round trip, % of the premium: fees plus the half-spread a mid fill may not get live
MIN_TRADES = 100
SEED = 7
SHADOW_LOGS = {"fades": "fades.jsonl", "ah": "afterhours.jsonl", "vwap": "vwap.jsonl", "shadow": "shadow.jsonl"}
CHECKS = ("luck", "tries", "edge", "size", "sealed")


def tries_bar(n: int) -> float:
    """The t-stat the best of n no-edge ideas stays under 95% of the time: Phi^-1(0.95^(1/n))."""
    return NormalDist().inv_cdf(0.95 ** (1 / max(1, n)))


def ideas(journal: list[dict], rows: list[dict], shadow: dict[str, int], extra: int = 0) -> dict:
    """Every idea tested, by name: graveyard setups, tags on paper trades, shadow tests with any rows, plus extra
    (ideas tested off the books, such as replays never logged)."""
    names = {r["setup"] for r in rows}
    names |= {graveyard.name(t) for e in journal if e.get("action") == "trade" and e.get("paper")
              for t in record.tags(e)}
    names |= {k for k, n in shadow.items() if n}
    return {"n": len(names) + max(0, extra), "names": sorted(names), "extra": max(0, extra)}


def trade_r(e: dict, risk_usd: float) -> float:
    """A closed trade's R: P/L per $1 of premium. pnl_pct when the journal has it, else P/L over the risk budget."""
    if e.get("pnl_pct") is not None:
        return e["pnl_pct"] / 100
    return e["pnl"] / risk_usd if risk_usd else 0.0


def closed_trades(journal: list[dict], since: str = "") -> list[dict]:
    """Closed paper trades (journal exits with a P/L) from `since` on, each with its entry's setup tags."""
    out = []
    for e in journal:
        if e.get("action") != "exit" or e.get("pnl") is None or not e.get("paper") or e["time"] < since:
            continue
        entry = record._entry_trade(e, journal)
        out.append({**e, "setups": [graveyard.name(t) for t in record.tags(entry)],
                    "read": reads.cited((entry or {}).get("source", ""))})
    return out


ATR_PCT_BUCKETS = ((3.0, "atr under 3%"), (6.0, "atr 3-6%"), (float("inf"), "atr 6%+"))


def atr_bucket(trend: dict | None) -> str:
    """Which ATR % bucket a read's trend falls in, or "unknown"."""
    pct = (trend or {}).get("atr_pct")
    if isinstance(pct, bool) or not isinstance(pct, (int, float)):
        return "unknown"
    return next(name for top, name in ATR_PCT_BUCKETS if pct < top)


def by_trend(trades: list[dict], risk_usd: float, cost_pct: float = COST_PCT, load_read=None) -> dict:
    """Closed trades grouped by the trend on the read each one cited: by ADX (trending, flat, unknown) and by ATR %
    of the price. Each group: trades, wins, win rate, total and mean R after costs. Reads only."""
    load_read = load_read or reads.load

    def trend_of(t):
        try:
            return load_read(t["read"]).get("trend") if t.get("read") else None
        except (ValueError, OSError):
            return None

    def group(key):
        out = {}
        for t in trades:
            r = trade_r(t, risk_usd) - cost_pct / 100
            g = out.setdefault(key(t), {"trades": 0, "wins": 0, "total_r": 0.0})
            g["trades"] += 1
            g["wins"] += r > 0
            g["total_r"] += r
        return {k: {**g, "win_rate": round(g["wins"] / g["trades"], 3), "total_r": round(g["total_r"], 3),
                    "mean_r": round(g["total_r"] / g["trades"], 4)} for k, g in sorted(out.items())}

    trends = {id(t): trend_of(t) for t in trades}
    return {"by_adx": group(lambda t: reads.adx_bucket({"trend": trends[id(t)]})),
            "by_atr_pct": group(lambda t: atr_bucket(trends[id(t)]))}


def _stats(rs: list[float]) -> dict:
    n = len(rs)
    mean = sum(rs) / n if n else 0.0
    sd = statistics.stdev(rs) if n > 1 else 0.0
    t = mean / (sd / math.sqrt(n)) if n > 1 and sd > 0 else 0.0
    return {"n": n, "total": sum(rs), "mean": mean, "sd": sd, "t": t}


def luck(rs: list[float], runs: int = RUNS, seed: int = SEED) -> dict:
    """Where the setup's total R ranks among `runs` no-edge traders with the same per-trade volatility. A trader's
    total over n trades of N(0, sd) is N(0, sd * sqrt(n)), so each is one draw."""
    s = _stats(rs)
    if s["n"] < 2 or s["sd"] == 0:
        return {"rank_pct": None, "total_r": round(s["total"], 3)}
    rng, scale = random.Random(seed), s["sd"] * math.sqrt(s["n"])
    below = sum(rng.gauss(0.0, scale) < s["total"] for _ in range(runs))
    return {"rank_pct": round(below / runs * 100, 2), "total_r": round(s["total"], 3), "traders": runs}


def edge(raw: list[float], cost_pct: float) -> dict:
    """Win rate, average win and loss (R, before costs) and the edge per trade before and after costs."""
    wins, losses = [r for r in raw if r > 0], [r for r in raw if r <= 0]
    n, cost = len(raw), cost_pct / 100
    p = len(wins) / n if n else None
    w = sum(wins) / len(wins) if wins else 0.0
    loss = -sum(losses) / len(losses) if losses else 0.0
    before = p * w - (1 - p) * loss if n else None
    return {"win_rate": round(p, 3) if p is not None else None, "avg_win_r": round(w, 3), "avg_loss_r": round(loss, 3),
            "edge_before_r": round(before, 4) if before is not None else None, "cost_r": round(cost, 4),
            "edge_after_r": round(before - cost, 4) if before is not None else None,
            "breakeven_win_rate": round(1 / (1 + w / loss), 3) if w and loss else None}


def size(rs: list[float], risks=RISKS, runs: int = RUNS, trades: int = TRADES, seed: int = SEED) -> list[dict]:
    """`runs` runs of `trades` trades drawn (with replacement) from rs, at each % of the account risked a trade:
    the median end multiple and the 95% worst drawdown. Every size sees the same draws."""
    if len(rs) < 2:
        return []
    rng, idx = random.Random(seed), range(len(rs))
    logs = {f: [math.log(max(1e-12, 1 + f / 100 * r)) for r in rs] for f in risks}
    ends, dds = {f: [] for f in risks}, {f: [] for f in risks}
    for _ in range(runs):
        draws = rng.choices(idx, k=trades)
        for f in risks:
            cum = list(accumulate(map(logs[f].__getitem__, draws)))
            peaks = accumulate(cum, max, initial=0.0)
            deepest = max(p - c for p, c in zip(peaks, cum))
            ends[f].append(cum[-1])
            dds[f].append(1 - math.exp(-max(0.0, deepest)))
    return [{"risk_pct": f, "median_multiple": round(math.exp(statistics.median(ends[f])), 3),
             "worst_drawdown_95_pct": round(statistics.quantiles(dds[f], n=20)[-1] * 100, 1)} for f in risks]


def _verdict(ok: bool | None, n: int) -> str:
    if n < 2 or ok is None:
        return "no data"
    if n < MIN_TRADES:
        return "too few"
    return "pass" if ok else "fail"


def check_setup(name: str, trades: list[dict], n_ideas: int, risk_usd: float, max_dd_pct: float,
                cost_pct: float = COST_PCT, before: float | None = None, runs: int = RUNS, seed: int = SEED) -> dict:
    """The five checks for one setup's closed paper trades, each with its numbers, a verdict and why."""
    raw = [trade_r(e, risk_usd) for e in trades]
    rs = [r - cost_pct / 100 for r in raw]
    s, n = _stats(rs), len(rs)
    few = f" ({n} of {MIN_TRADES} trades)" if n < MIN_TRADES else ""
    out = {"setup": name, "trades": n, "pnl_usd": round(sum(e["pnl"] for e in trades), 2),
           "mean_r_after_cost": round(s["mean"], 4), "t_stat": round(s["t"], 3)}

    lk = luck(rs, runs, seed)
    ok = None if lk["rank_pct"] is None else lk["rank_pct"] > 95
    why = ("no spread of results to rank" if ok is None else
           f"ranks above {lk['rank_pct']:g}% of {runs:,} no-edge traders; needs above 95%{few}")
    out["luck"] = {**lk, "verdict": _verdict(ok, n), "why": why}

    bar = tries_bar(n_ideas)
    ok = None if n < 2 else s["t"] > bar
    out["tries"] = {"ideas": n_ideas, "bar": round(bar, 3), "t_stat": round(s["t"], 3), "verdict": _verdict(ok, n),
                    "why": f"t-stat {s['t']:.2f} vs the bar {bar:.2f} for {n_ideas} ideas tested{few}"}

    ed = edge(raw, cost_pct)
    ok = None if ed["edge_after_r"] is None else ed["edge_after_r"] > 0
    why = ("no closed trades" if ok is None else
           f"{ed['edge_after_r']:+.3f}R a trade after {cost_pct:g}% assumed costs (win rate {ed['win_rate']:.0%}, "
           f"avg win {ed['avg_win_r']:.2f}R, avg loss {ed['avg_loss_r']:.2f}R){few}")
    out["edge"] = {**ed, "cost_pct": cost_pct, "verdict": _verdict(ok, n), "why": why}

    sims = size(rs, runs=runs, seed=seed)
    cur = next((x for x in sims if x["risk_pct"] == sizing.OPTION_RISK_PCT), None)
    ok = None if cur is None else cur["worst_drawdown_95_pct"] < max_dd_pct
    why = ("too few trades to resample" if cur is None else
           f"at the bot's {sizing.OPTION_RISK_PCT:g}% risk, 95% worst drawdown {cur['worst_drawdown_95_pct']:g}% vs "
           f"the {max_dd_pct:g}% drawdown pause; " + ", ".join(
               f"{x['risk_pct']:g}%: x{x['median_multiple']:.2f} median, {x['worst_drawdown_95_pct']:g}% worst"
               for x in sims) + few)
    out["size"] = {"runs": runs, "trades": TRADES, "sizes": sims, "bar_pct": max_dd_pct,
                   "current_risk_pct": sizing.OPTION_RISK_PCT, "verdict": _verdict(ok, n), "why": why}

    total = s["total"]
    if n == 0:
        ok, why = None, "no forward paper trades yet"
    elif before is None:
        ok = total > 0
        why = f"paper total {total:+.2f}R; no earlier test result given (--before), so only its sign is checked{few}"
    else:
        ok = total > 0 and before > 0
        why = f"paper total {total:+.2f}R vs the earlier test's {before:+g} (needs both above 0){few}"
    out["sealed"] = {"total_r": round(total, 3), "before": before, "verdict": _verdict(ok, n), "why": why}

    verdicts = [out[c]["verdict"] for c in CHECKS]
    out["overall"] = ("pass" if all(v == "pass" for v in verdicts) else
                      "luck until it proves otherwise" if "fail" in verdicts else
                      f"not proven yet ({n} of {MIN_TRADES} trades)")
    return out


def report(journal: list[dict], rows: list[dict], shadow: dict[str, int], starting_cash: float, max_dd_pct: float,
           since: str = "", cost_pct: float = COST_PCT, before: dict[str, float] | None = None, extra_tries: int = 0,
           runs: int = RUNS, seed: int = SEED, winprob: dict | None = None, trend: bool = False,
           load_read=None, shadow_trades: dict | None = None) -> dict:
    """The five checks for every setup with closed paper trades, and for all of them together (`all`, left out when
    one setup holds every trade). trend=True adds by_trend's breakdown of every closed trade; shadow_trades (a
shadow.summary) adds the shadow-trade section, apart from the setups."""
    before = {graveyard.name(k): v for k, v in (before or {}).items()}
    trades = closed_trades(journal, since)
    tried = ideas(journal, rows, shadow, extra_tries)
    risk_usd = starting_cash * sizing.OPTION_RISK_PCT / 100
    groups = {"all": trades}
    for s in sorted({s for t in trades for s in t["setups"]}):
        groups[s] = [t for t in trades if s in t["setups"]]
    if len(groups) == 2 and len(groups[next(iter(set(groups) - {"all"}))]) == len(trades):
        del groups["all"]  # one setup holds every trade: "all" would repeat it
    setups = [check_setup(name, ts, tried["n"], risk_usd, max_dd_pct, cost_pct, before.get(name), runs, seed)
              for name, ts in groups.items()]
    out = {"since": since or None, "ideas_tested": tried, "cost_pct": cost_pct, "runs": runs, "seed": seed,
           "min_trades": MIN_TRADES, "setups": setups}
    if winprob is not None:
        out["winprob"] = {k: winprob.get(k) for k in ("closed", "brier", "baseline")}
    if trend:
        out["by_trend"] = by_trend(trades, risk_usd, cost_pct, load_read)
    if shadow_trades is not None:
        out["shadow_trades"] = shadow_section(shadow_trades)
    return out


def shadow_section(summ: dict) -> dict:
    """The shadow trades' record for the report: all of them, the gate's passed and rejected picks, and how close
    each is to MIN_TRADES. Kept apart from the paper setups: stock R, no orders."""
    groups = {"all": summ["all"], **{k: summ["by_gate"].get(k) for k in ("passed", "rejected")}}
    rows = []
    for name, g in groups.items():
        g = g or {"trades": 0, "wins": 0, "win_rate": None, "total_r": 0.0, "mean_r": None, "t_stat": None}
        n = g["trades"]
        verdict = ("no data" if n < 2 or g["mean_r"] is None else
                   f"too few ({n} of {MIN_TRADES})" if n < MIN_TRADES else
                   "positive" if g["mean_r"] > 0 else "not positive")
        rows.append({"group": name, **g, "verdict": verdict})
    return {"days": summ["days"], "groups": rows, "by_rejection": summ.get("by_rejection", {})}


def render(rep: dict) -> str:
    """The report as text: the inputs, then one table per setup (check, result, why)."""
    tried = rep["ideas_tested"]
    names = ", ".join(tried["names"]) or "none logged"
    if tried["extra"]:
        names += f", plus {tried['extra']} off the books"
    lines = ["Quant checks (read-only; changes no trades)", "",
             f"Data: closed paper trades{' from ' + rep['since'] if rep['since'] else ''}. R = P/L per $1 of premium.",
             f"Ideas tested (N): {tried['n']} ({names}).",
             f"Costs: {rep['cost_pct']:g}% of the premium a round trip, assumed (paper fills already cross the spread "
             "on market and stop exits).",
             f"Simulations: {rep['runs']:,} runs, seed {rep['seed']}. Under {rep['min_trades']} trades a check shows "
             "its numbers but not a pass."]
    wp = rep.get("winprob")
    if wp and wp.get("brier") is not None:
        lines.append(f"Win-chance log: Brier {wp['brier']:.3f} over {wp['closed']} closed forecasts "
                     f"(always saying 50% scores {wp['baseline']:g}; lower is better).")
    for s in rep["setups"]:
        lines += ["", f"{s['setup']}: {s['trades']} trades, ${s['pnl_usd']:,.2f}, "
                      f"{s['mean_r_after_cost']:+.3f}R a trade after costs. Overall: {s['overall']}.", "",
                  "| Check | Result | Why |", "|---|---|---|"]
        lines += [f"| {c} | {s[c]['verdict']} | {s[c]['why']} |" for c in CHECKS]
    sh = rep.get("shadow_trades")
    if sh is not None:
        lines += ["", f"Shadow trades (fp shadow; simulated buys at the open, no orders; stock R after slippage, "
                      f"kept apart from the paper trades above): {sh['days']} days.", "",
                  "| Picks | Trades | Win rate | Total R | Mean R | t-stat | Status |", "|---|---|---|---|---|---|---|"]
        for g in sh["groups"]:
            wr = f"{g['win_rate']:.0%}" if g["win_rate"] is not None else "-"
            mr = f"{g['mean_r']:+.3f}" if g["mean_r"] is not None else "-"
            ts = f"{g['t_stat']:.2f}" if g["t_stat"] is not None else "-"
            lines.append(f"| {g['group']} | {g['trades']} | {wr} | {g['total_r']:+.2f} | {mr} | {ts} "
                         f"| {g['verdict']} |")
    bt = rep.get("by_trend")
    if bt is not None:
        lines += ["", "By trend on the cited read (a breakdown, not a check; R after costs):"]
        for title, groups in (("ADX (trending is 25 and up)", bt["by_adx"]), ("ATR % of the price", bt["by_atr_pct"])):
            lines += ["", f"| {title} | Trades | Win rate | Total R | Mean R |", "|---|---|---|---|---|"]
            lines += [f"| {k} | {g['trades']} | {g['win_rate']:.0%} | {g['total_r']:+.2f} | {g['mean_r']:+.3f} |"
                      for k, g in groups.items()] or ["| none | 0 | - | - | - |"]
    return "\n".join(lines)
