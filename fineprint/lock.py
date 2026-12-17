"""One machine at a time: a session lock in private/state/session.lock, synced through the private repo.

The pre-market cycle acquires the lock (then commits and pushes it) before placing orders; exit checks on the
machine that holds it refresh it (`fp lock refresh`, at most once every REFRESH_MINUTES) so it stays fresh all
day; the last check after the close releases it. A lock held by another machine blocks orders and paper writes
until it's older than STALE_HOURS, so a machine that crashed or slept can't block the other one forever.
"""

import json
import socket
from datetime import datetime, timedelta
from pathlib import Path

from . import paths

LOCK = paths.STATE / "session.lock"
STALE_HOURS = 3  # a machine that stopped refreshing (crashed, slept) stops blocking the others after this
REFRESH_MINUTES = 60  # exit checks refresh the holder's lock once it's this old, so it never goes stale midday


def machine() -> str:
    """This machine's name, as the lock records it."""
    return socket.gethostname()


def read(path: Path = LOCK) -> dict | None:
    """The lock as recorded (machine and time), or None when no machine holds it."""
    return json.loads(path.read_text()) if path.exists() else None


def held_elsewhere(path: Path | None = None, me: str | None = None, now: datetime | None = None) -> str | None:
    """Why another machine holds a fresh lock (under STALE_HOURS old), or None when this machine may act."""
    me, now = me or machine(), now or datetime.now()
    held = read(path or LOCK)
    if held and held["machine"] != me:
        age = now - datetime.fromisoformat(held["time"])
        if age < timedelta(hours=STALE_HOURS):
            return (f"{held['machine']} holds the session lock since {held['time']} "
                    f"({int(age.total_seconds() // 60)} min ago)")
    return None


def acquire(path: Path = LOCK, me: str | None = None, now: datetime | None = None) -> dict:
    """Take the lock for this machine; raises ValueError when another machine holds a fresh one."""
    me, now = me or machine(), now or datetime.now()
    if why := held_elsewhere(path, me, now):
        raise ValueError(f"{why}; place no orders from this machine")
    lock = {"machine": me, "time": now.isoformat(timespec="seconds")}
    paths.ensure(path.parent)
    path.write_text(json.dumps(lock))
    return lock


def refresh(path: Path | None = None, me: str | None = None, now: datetime | None = None) -> dict:
    """Renew this machine's own lock once it's REFRESH_MINUTES old. Never takes a lock this machine doesn't hold:
    an exit check on a spare machine must not claim the day."""
    path, me, now = path or LOCK, me or machine(), now or datetime.now()
    held = read(path)
    if not held or held["machine"] != me:
        return {"refreshed": False, "held_by": held["machine"] if held else None}
    if now - datetime.fromisoformat(held["time"]) < timedelta(minutes=REFRESH_MINUTES):
        return {"refreshed": False, "held_by": me}
    path.write_text(json.dumps({"machine": me, "time": now.isoformat(timespec="seconds")}))
    return {"refreshed": True, "held_by": me}


def release(path: Path = LOCK, me: str | None = None) -> dict:
    """Remove the lock if this machine holds it; otherwise say who does."""
    me = me or machine()
    held = read(path)
    if held and held["machine"] == me:
        path.unlink()
        return {"released": True}
    return {"released": False, "held_by": held["machine"] if held else None}
