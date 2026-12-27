"""The strategy graveyard: every setup or rule idea that was rejected or retired, with the rule or test that did it
and why, so a dead idea isn't quietly tested again later and taken for a new one.

Candidate trades aren't logged here: the stocks an agent passed on are in its own log (strategy.py). The graveyard is for the setups and ideas behind them:

    rejected   an idea that was tested or proposed and turned down (a rule change the owner declined at a weekly
               review): `fp graveyard add`
    retired    a setup that traded and was stopped: by hand (`fp graveyard add --kind retired`), or by the setup
               drawdown stop (setupstop.py), which writes the row itself when it refuses an entry
    revived    the owner's call to bring a buried setup back (`fp graveyard revive`); its drawdown then counts again
               from that day

A setup is named by its thesis tag without brackets ("fine-print" for "[fine-print] ..."). Its latest row says where it
stands: rejected or retired means buried, and a buried setup takes no paper entries until it's revived. Rows go to
private/logs/graveyard.jsonl and are never edited: the history is the point.
"""

import json
import re
from datetime import datetime
from pathlib import Path

from . import paths

LOG = paths.LOGS / "graveyard.jsonl"
KINDS = ("rejected", "retired")      # what `fp graveyard add` writes; "revived" comes only from revive()
BURIED = ("rejected", "retired")
RENAMED = {"drift": "fine-print"}    # the strategy's old name: records that carry it still count
NAME_RE = re.compile(r"^[a-z][a-z0-9 _-]*$")


def name(setup: str) -> str:
    """A setup's name as the graveyard keys it: "[fine-print]", "fine-print" and " Fine-print " are the same setup, and so is the
    name it had before (RENAMED)."""
    n = setup.strip().strip("[]").strip().lower()
    if not NAME_RE.match(n):
        raise ValueError(f"bad setup name {setup!r}: letters, digits, spaces, - and _ (a thesis tag like fine-print)")
    return RENAMED.get(n, n)


def load(log: Path = LOG) -> list[dict]:
    """Every graveyard row, oldest first."""
    if not log.exists():
        return []
    rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [{**r, "setup": name(r["setup"])} for r in rows]


def _append(row: dict, log: Path) -> dict:
    paths.ensure(log.parent)
    with open(log, "a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")
    return row


def history(setup: str, rows: list[dict]) -> list[dict]:
    """Every row for one setup, oldest first."""
    n = name(setup)
    return [r for r in rows if r["setup"] == n]


def latest(setup: str, rows: list[dict]) -> dict | None:
    """The setup's latest row, or None when the graveyard has never heard of it."""
    h = history(setup, rows)
    return h[-1] if h else None


def buried(setup: str, rows: list[dict]) -> dict | None:
    """The row that buried the setup when it's rejected or retired now (not revived since), else None."""
    row = latest(setup, rows)
    return row if row and row["kind"] in BURIED else None


def revived_at(setup: str, rows: list[dict]) -> str | None:
    """When the setup was last revived (ISO time), or None."""
    times = [r["time"] for r in history(setup, rows) if r["kind"] == "revived"]
    return times[-1] if times else None


def add(setup: str, kind: str, rule: str, reason: str, evidence: str | None = None, log: Path = LOG,
        now: datetime | None = None) -> dict:
    """Bury a setup or idea. ValueError for an unknown kind, an empty rule or reason, or a setup already buried
    (its first burial stands; revive it first to bury it again)."""
    n = name(setup)
    if kind not in KINDS:
        raise ValueError(f"--kind is one of {', '.join(KINDS)}")
    if not rule.strip() or not reason.strip():
        raise ValueError("--rule (the test or review that rejected it) and --reason are both needed")
    if row := buried(n, load(log)):
        raise ValueError(f"{n} is already {row['kind']} ({row['time'][:10]}: {row['reason']})")
    row = {"time": (now or datetime.now()).isoformat(timespec="seconds"), "setup": n, "kind": kind,
           "rule": rule.strip(), "reason": reason.strip()}
    if evidence and evidence.strip():
        row["evidence"] = evidence.strip()
    return _append(row, log)


def revive(setup: str, reason: str, log: Path = LOG, now: datetime | None = None) -> dict:
    """The owner brings a buried setup back. Its drawdown counts again from now. ValueError when it isn't buried."""
    n = name(setup)
    if not reason.strip():
        raise ValueError("--reason is needed: what changed since it was buried")
    if not buried(n, load(log)):
        raise ValueError(f"{n} isn't in the graveyard (nothing to revive)")
    return _append({"time": (now or datetime.now()).isoformat(timespec="seconds"), "setup": n, "kind": "revived",
                    "rule": "owner", "reason": reason.strip()}, log)


def check(setup: str, rows: list[dict]) -> dict:
    """Before testing or proposing an idea: is it buried, and what happened to it before?"""
    n = name(setup)
    row = buried(n, rows)
    return {"setup": n, "buried": bool(row), "status": (latest(n, rows) or {}).get("kind", "never buried"),
            "history": history(n, rows)}


def summary(rows: list[dict]) -> dict:
    """Every setup the graveyard knows, with where it stands now and how often it was buried."""
    out = {}
    for r in rows:
        s = out.setdefault(r["setup"], {"setup": r["setup"], "burials": 0})
        s["burials"] += r["kind"] in BURIED
        s.update(status=r["kind"], since=r["time"][:10], rule=r["rule"], reason=r["reason"])
    return {"setups": len(out), "buried": sum(s["status"] in BURIED for s in out.values()),
            "rows": sorted(out.values(), key=lambda s: s["since"], reverse=True)}
