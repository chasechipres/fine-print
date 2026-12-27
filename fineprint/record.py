"""Track record: realized P/L from closed trades (the journal's exits), split by the entry's confidence and setup tag.

`fp record --readme` rewrites the block between the track-record markers in private/README.md.
"""

import json
import re
from datetime import date
from pathlib import Path

from . import graveyard, paths

JOURNAL = paths.LOGS / "journal.jsonl"
README = paths.README
START, END = "<!-- track-record:start -->", "<!-- track-record:end -->"


def load(path: Path = JOURNAL) -> list[dict]:
    """Every journal entry, oldest first."""
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


BANDS = [("low (<0.4)", 0.0, 0.4), ("mid (0.4-0.6)", 0.4, 0.6), ("high (>=0.6)", 0.6, 1.01)]


def _entry_trade(exit_entry: dict, entries: list[dict]) -> dict | None:
    """The latest `trade` entry for the same symbol before this exit."""
    trades = [e for e in entries if e["action"] == "trade" and e["symbol"] == exit_entry["symbol"]
              and e["time"] <= exit_entry["time"]]
    return trades[-1] if trades else None


TAG_RE = re.compile(r"\[([a-z][a-z -]*)\]\s*")  # leading tags: "[fine-print] [trial] ..." has both


def tags(entry: dict | None) -> list[str]:
    """The setup tags a trade's thesis starts with, by the names setups go by now."""
    thesis, out = (entry or {}).get("thesis", "").strip(), []
    while m := TAG_RE.match(thesis):
        out.append(graveyard.name(m.group(1)))
        thesis = thesis[m.end():]
    return out


def entry_confidence(exit_entry: dict, entries: list[dict]) -> float | None:
    """The confidence of the trade an exit closed, or None when it can't be found."""
    trade = _entry_trade(exit_entry, entries)
    return trade.get("confidence") if trade else None


def _group(trades: list[dict]) -> dict:
    return {"closed": len(trades), "wins": sum(1 for e in trades if e["pnl"] > 0),
            "pnl": round(sum(e["pnl"] for e in trades), 2)}


def summarize(entries: list[dict]) -> dict:
    """The track record from closed trades: wins and realized P/L overall, by entry confidence and by setup tag."""
    live = [{**e, "entry_confidence": entry_confidence(e, entries)}
            for e in entries if e["action"] == "exit" and e.get("pnl") is not None]
    bands = []
    for label, lo, hi in BANDS:
        b = [e for e in live if e["entry_confidence"] is not None and lo <= e["entry_confidence"] < hi]
        bands.append({"band": label, **_group(b)})
    for e in live:
        e["tags"] = tags(_entry_trade(e, entries))
    entered = [t for e in entries if e["action"] == "trade" for t in tags(e)]
    by_tag = [{"tag": t, "entered": entered.count(t), **_group([e for e in live if t in e["tags"]])}
              for t in sorted(set(entered))]
    return {"live": {"trades": live, "closed": len(live), "wins": sum(1 for e in live if e["pnl"] > 0),
                     "realized_pnl": round(sum(e["pnl"] for e in live), 2)},
            "by_confidence": bands, "by_tag": by_tag}


def _rate(wins: int, n: int) -> str:
    return f"{wins}/{n} ({wins / n:.0%})" if n else "n/a"


RECENT = 10  # closed trades listed in full; older ones fold into a <details> block


def _trade_rows(trades: list[dict]) -> list[str]:
    rows = ["| Closed | Ticker | P/L | P/L % |", "|---|---|---|---|"]
    for e in trades:
        pct = "n/a" if e.get("pnl_pct") is None else f"{e['pnl_pct']:+.1f}%"
        rows.append(f"| {e['time'][:10]} | {e['symbol']} | ${e['pnl']:,.2f} | {pct} |")
    return rows


def render(s: dict, paper: dict, account_value: float | None = None, today: date | None = None) -> str:
    """Summary tables first, then the newest RECENT closed trades; the full list folds into <details>. paper: the paper
    account's summary; account_value replaces its value when given."""
    live = s["live"]
    value = account_value or paper["value"]
    lines = [f"_Updated {(today or date.today()).isoformat()} by `fp record --readme`._", "",
             f"**Paper trades (from {paper['started'][:10]}, ${paper['starting_cash']:,.2f} start)**", "",
             "| Paper value | Return | Closed trades | Win rate | Realized P/L |", "|---|---|---|---|---|",
             f"| ${value:,.2f} | {paper['return_pct']:+.2f}% | {live['closed']} | "
             f"{_rate(live['wins'], live['closed'])} | ${live['realized_pnl']:,.2f} |", ""]
    if s.get("by_tag"):
        lines += ["**By setup tag** (trials and tagged setups; the weekly review scores them from here)", "",
                  "| Tag | Entered | Closed | Win rate | P/L |", "|---|---|---|---|---|"]
        for t in s["by_tag"]:
            lines.append(f"| {t['tag']} | {t['entered']} | {t['closed']} | {_rate(t['wins'], t['closed'])} | "
                         f"${t['pnl']:,.2f} |")
        lines.append("")
    if any(b["closed"] for b in s.get("by_confidence", [])):
        lines += ["**By entry confidence**", "", "| Confidence | Closed | Win rate | P/L |", "|---|---|---|---|"]
        for b in s["by_confidence"]:
            lines.append(f"| {b['band']} | {b['closed']} | {_rate(b['wins'], b['closed'])} | ${b['pnl']:,.2f} |")
        lines.append("")
    newest = sorted(live["trades"], key=lambda e: e["time"], reverse=True)
    if newest:
        title = "Closed trades" if len(newest) <= RECENT else f"Last {RECENT} closed trades"
        lines += [f"**{title}** (newest first)", ""] + _trade_rows(newest[:RECENT]) + [""]
    if len(newest) > RECENT:
        lines += ["<details>", f"<summary>All {len(newest)} closed trades</summary>", ""]
        lines += _trade_rows(newest) + ["", "</details>", ""]
    return "\n".join(lines).rstrip("\n")


def write_readme(block: str, path: Path = README) -> None:
    """Replace the track-record block in private/README.md with `block`."""
    text = path.read_text(encoding="utf-8")
    if START not in text or END not in text:
        raise ValueError(f"README has no {START} ... {END} block")
    text = re.sub(re.escape(START) + r".*?" + re.escape(END), lambda _: f"{START}\n{block}\n{END}", text,
                  flags=re.S)
    path.write_text(text, encoding="utf-8")
