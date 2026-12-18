"""Publish closed paper trades to a website's ingest API (optional; nothing here places or changes an order).

Off unless INGEST_TOKEN is set, in the shell or in the repo's git-ignored .env. Then every `fp sync` (and
`fp site push`) sends each fill of every **closed** paper position, buy and sell, to FP_INGEST_URL (default
https://chasechipres.com/api/ingest/trades) as one JSON object per fill:

    {"instrument": "NVDA 2026-12-24 200C", "symbol": "NVDA", "asset": "option", "side": "buy", "quantity": 2,
     "price": 3.45, "multiplier": 100, "filled_at": "2026-12-18T14:31:00Z", "mode": "paper"}

with `Authorization: Bearer <INGEST_TOKEN>` and an `Idempotency-Key` that's unique per fill
(fp-paper-<paper run start>-<order id>), so a resend is stored once. Fills of a position that's still open are
held back until it closes. The site works out percentages from the fills; this module sends no account value,
cash or P/L. Paper only: live fills are never sent.

Failing soft: a network error, a timeout or a refused token stops the run quietly and the next sync tries again;
a fill the API rejects as invalid (422) is logged and not retried. What was sent is kept in
private/state/site_sent.json, local to this machine. Fill times are read as this machine's local time, as the
paper account writes them.
"""

import json
import os
import re
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from . import news, paper, paths

DEFAULT_URL = "https://chasechipres.com/api/ingest/trades"
SENT = paths.STATE / "site_sent.json"
TIMEOUT = 5  # seconds per request: a sync never waits long on the website
MAX_PER_RUN = 50  # fills sent per run; the rest go on the next sync


def config() -> tuple[str, str] | None:
    """(url, token) from the environment or the repo's .env, or None when publishing is off."""
    news.load_env()
    token = os.environ.get("INGEST_TOKEN", "").strip()
    if not token:
        return None
    return os.environ.get("FP_INGEST_URL", "").strip() or DEFAULT_URL, token


def _key_part(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9._:-]", "-", text)


def _utc(stamp: str) -> str:
    t = datetime.fromisoformat(stamp)
    t = t.astimezone(timezone.utc)  # a naive time is this machine's local time
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def closed_fills(state: dict) -> tuple[list[dict], int]:
    """Every fill of a closed position, oldest first, as the ingest API takes it, and how many fills are held
    back because their position is still open."""
    run = _key_part(state["started"])
    by_key: dict[str, list[dict]] = {}
    filled = [o for o in state["orders"] if o.get("state") == "filled"]
    for o in sorted(filled, key=lambda o: (o["filled"], o["id"])):
        by_key.setdefault(o["key"], []).append(o)
    out, held = [], 0
    for key, orders in by_key.items():
        k = paper.parse_key(key)
        lot, qty = [], 0.0
        for o in orders:
            lot.append(o)
            qty += o["qty"] if o["side"] == "buy" else -o["qty"]
            if qty <= 1e-9:
                for f in lot:
                    out.append({"key": f"fp-paper-{run}-{f['id']}", "trade": {
                        "instrument": k["key"], "symbol": k["symbol"], "asset": k["asset"], "side": f["side"],
                        "quantity": f["qty"], "price": f["fill_price"], "multiplier": k["mult"],
                        "filled_at": _utc(f["filled"]), "mode": "paper"}})
                lot, qty = [], 0.0
        held += len(lot)
    out.sort(key=lambda f: (f["trade"]["filled_at"], f["key"]))
    return out, held


def _load_sent(path: Path, run: str) -> dict:
    sent = json.loads(path.read_text()) if path.exists() else {}
    if sent.get("run") != run:  # a restarted paper account numbers its orders from 1 again
        sent = {"run": run, "sent": [], "rejected": {}}
    return sent


def _post(url: str, token: str, key: str, trade: dict, timeout: float = TIMEOUT) -> tuple[int, str]:
    req = urllib.request.Request(url, data=json.dumps(trade).encode(), method="POST", headers={
        "Authorization": f"Bearer {token}", "Idempotency-Key": key, "Content-Type": "application/json",
        "User-Agent": "fine-print"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, ""
    except urllib.error.HTTPError as e:
        return e.code, e.read(2000).decode(errors="replace")


def status(paper_path: Path | None = None, sent_path: Path = SENT) -> dict:
    """What a push would send, without sending anything."""
    cfg = config()
    out: dict = {"publishing": "on" if cfg else "off (set INGEST_TOKEN)"}
    if cfg:
        out["url"] = cfg[0]
    if not (paper_path or paper.PAPER).exists():
        return {**out, "paper_account": "none"}
    state = paper.load(paper_path)
    fills, held = closed_fills(state)
    sent = _load_sent(sent_path, state["started"])
    done = set(sent["sent"]) | set(sent["rejected"])
    return {**out, "closed_fills": len(fills), "sent": len(sent["sent"]), "rejected": len(sent["rejected"]),
            "pending": sum(f["key"] not in done for f in fills), "held_open": held}


def push(paper_path: Path | None = None, sent_path: Path = SENT, post=_post, limit: int = MAX_PER_RUN) -> dict:
    """Send the closed paper fills not sent yet. Never raises for a network or server problem."""
    cfg = config()
    if not cfg:
        return {"skipped": "publishing is off (no INGEST_TOKEN)"}
    if not (paper_path or paper.PAPER).exists():
        return {"skipped": "no paper account here"}
    url, token = cfg
    state = paper.load(paper_path)
    fills, held = closed_fills(state)
    sent = _load_sent(sent_path, state["started"])
    done = set(sent["sent"]) | set(sent["rejected"])
    todo = [f for f in fills if f["key"] not in done]
    res: dict = {"sent": 0, "rejected": 0, "pending": len(todo), "held_open": held}
    for f in todo[:limit]:
        if f["trade"]["price"] < 0:  # a spread can fill at a negative net; the API takes prices from 0
            sent["rejected"][f["key"]] = "negative fill price"
            res["rejected"] += 1
            continue
        try:
            code, body = post(url, token, f["key"], f["trade"])
        except (OSError, ValueError) as e:  # URLError, timeouts and connection resets are OSErrors
            res["stopped"] = f"couldn't reach the site: {e}"
            break
        if code in (200, 201):
            sent["sent"].append(f["key"])
            res["sent"] += 1
        elif code == 422:
            sent["rejected"][f["key"]] = body[:300]
            res["rejected"] += 1
        else:
            res["stopped"] = f"the site answered {code}" + (" (check INGEST_TOKEN)" if code == 401 else "")
            break
    res["pending"] -= res["sent"] + res["rejected"]
    if res["sent"] or res["rejected"]:
        paths.ensure(sent_path.parent)
        sent_path.write_text(json.dumps(sent, indent=2))
    return res
