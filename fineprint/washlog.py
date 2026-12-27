"""Wash-sale log (private/logs/wash_sales.jsonl): the bot's losing sales and their 30-day windows.

Every losing sale is logged by itself (strategy.py). While its window is open the bot doesn't buy the stock back (mine.py), and
the entries are a record for tax time. `note` says when the owner bought the same stock in the 30 days before: that already
washes the loss. A sale is never held back for it.
"""

import json
from datetime import date, datetime, timedelta
from pathlib import Path

from . import paths

LOG = paths.LOGS / "wash_sales.jsonl"
WINDOW_DAYS = 30  # a buy within 30 days before or after a loss sale can wash it


def load(path: Path = LOG) -> list[dict]:
    """Every logged loss exit and its wash-sale window, oldest first."""
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def add(symbol: str, loss: float, sold: str | None = None, note: str = "", path: Path = LOG) -> dict:
    """Record a closing sale at a loss. loss is the realized loss in dollars (positive number)."""
    if loss <= 0:
        raise ValueError("loss must be a positive dollar amount; gains don't start a wash-sale window")
    sold_on = date.fromisoformat(sold) if sold else date.today()
    entry = {"symbol": symbol.upper().lstrip("$"), "loss": round(loss, 2),
             "sold": sold_on.isoformat(), "window_start": (sold_on - timedelta(days=WINDOW_DAYS)).isoformat(),
             "window_end": (sold_on + timedelta(days=WINDOW_DAYS)).isoformat(), "note": note,
             "logged": datetime.now().isoformat(timespec="seconds")}
    if same := next((e for e in load(path) if all(e[k] == entry[k] for k in ("symbol", "loss", "sold"))), None):
        return same  # logged already
    paths.ensure(path.parent)
    with open(path, "a") as f:
        f.write(json.dumps(entry) + "\n")
    return entry


def active(today: date | None = None, path: Path = LOG) -> list[dict]:
    """Loss exits whose window hasn't ended: re-buying the symbol before window_end washes them."""
    today = today or date.today()
    return [e for e in load(path) if date.fromisoformat(e["window_end"]) >= today]
