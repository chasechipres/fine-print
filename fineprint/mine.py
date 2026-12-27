"""The owner's own stocks: what they hold and what they sold lately in their real accounts, so the bot doesn't buy it.

Buying a stock within 30 days of selling it at a loss, in any account, washes the loss. So the bot skips:
    held   every stock the owner holds: a buy here would wash a loss they take in the next 30 days
    sold   every stock they sold in the last WINDOW_DAYS days, unless it's known to have been a gain, or was in an IRA
           (a loss there isn't deductible)
    lost   every stock the bot itself sold at a loss in the last WINDOW_DAYS days (washlog.py, filled by strategy.py)
A leveraged fund counts as the stock behind it, and two share classes of a company as one. The tax rules don't settle
either, so this takes the careful side.

Only buys are refused. A position the bot already has can always be sold.

Whoever reads the owner's trades (a scheduled Claude task, or a person) saves them here with `fp mine save`. The rows go to
private/logs/my_stocks.jsonl, which syncs, so every run has the newest without a restart. They hold symbols and dates: `save`
refuses anything else, amounts included. The list is worked out from the rows each time, so entries end by themselves:
    list   everything held at one moment. The newest one replaces what came before it
    trade  one buy or sale since. Sent again under the same id, it replaces the first (to say it was a gain, for one)
    check  when somebody last looked, and what they couldn't explain
"""

import json
from datetime import date, datetime, timedelta
from pathlib import Path

from . import guardrails, leveraged, paths, reads, sessions, washlog

LOG = paths.LOGS / "my_stocks.jsonl"
WINDOW_DAYS = washlog.WINDOW_DAYS
OLD_LIST_DAYS = 45  # a list this old is worth asking for again: trades don't show splits, transfers or reinvested dividends
CLASSES = {"GOOG": "GOOGL", "BRK.B": "BRK.A", "FOX": "FOXA", "NWS": "NWSA", "UA": "UAA", "LEN.B": "LEN", "HEI.A": "HEI",
           "BF.A": "BF.B", "LBRDK": "LBRDA", "FWONK": "FWONA", "Z": "ZG", "CWEN.A": "CWEN", "MOG.B": "MOG.A"}

HELD = {"symbol", "of"}
TRADE = {"id", "at", "side", "symbol", "of", "account", "result", "none_left"}
KINDS = {"list": {"as_of", "held"}, "trade": TRADE, "check": {"through", "problems"}}
RESULTS, ACCOUNTS = ("gain", "loss", "unknown"), ("taxable", "ira")


def _symbol(s) -> str:
    s = str(s or "").upper().replace("-", ".")
    if not reads.TICKER_RE.fullmatch(s):
        raise ValueError(f"bad symbol {s!r}")
    return s


def stock(symbol: str, of: str | None = None) -> str:
    """The stock that counts for `symbol`: what a leveraged fund tracks, and one name for every share class."""
    s = symbol.upper().replace("-", ".")
    fund = leveraged.underlying(s)
    s = of or (fund[0] if fund else s)
    return CLASSES.get(s, s)


def _time(value, name: str) -> datetime:
    try:
        t = datetime.fromisoformat(str(value))
    except ValueError:
        t = None
    if not t or not t.tzinfo:
        raise ValueError(f"{name} is a date and time with its zone, like 2026-12-28T10:30:00-05:00, not {value!r}")
    return t


def _row(r, keys: set[str], what: str) -> dict:
    """One held stock or trade with exactly `keys`, so nothing private gets in and nothing is left to guess."""
    if not isinstance(r, dict) or set(r) != keys:
        raise ValueError(f"a {what} has exactly {', '.join(sorted(keys))} (no amounts, no account numbers): {sorted(r)}")
    fund = leveraged.underlying(sym := _symbol(r["symbol"]))
    of = _symbol(r["of"]) if r["of"] else None
    if fund and of != fund[0]:
        raise ValueError(f"{sym} is a fund on {fund[0]}: say that in `of`")
    return {**r, "symbol": sym, "of": of}


def save(form: dict, now: datetime, path: Path = LOG) -> dict:
    """Save what was read about the owner's trades, all of it or nothing:

        {"through": "<looked at everything up to this time>", "problems": ["a trade on 2026-12-28 with no order mail"],
         "list": {"as_of": "<time>", "held": [{"symbol": "XYZ", "of": null}]},
         "trades": [{"id": "<the mail's id>", "at": "<time>", "side": "sell", "symbol": "XYZL", "of": "XYZ",
                     "account": "taxable", "result": "unknown", "none_left": null}]}

    `list` is optional: only with a full list of what's held in every account. `of` is the stock behind a leveraged fund,
    null for anything else. `account` is ira for any IRA. `none_left` is true when the sale left none in any account, false
    when some is left, null when nobody knows."""
    if extra := set(form) - {"through", "problems", "list", "trades"}:
        raise ValueError(f"unknown: {', '.join(sorted(extra))}")
    through = _time(form.get("through"), "through")
    if through > now + timedelta(minutes=5):
        raise ValueError(f"through is in the future: {form['through']}")
    problems = form.get("problems") or []
    if not isinstance(problems, list) or not all(isinstance(p, str) for p in problems):
        raise ValueError("problems is a list of lines")
    rows, stamp = [], now.isoformat(timespec="seconds")
    if whole := form.get("list"):
        held = [_row(r, HELD, "held stock") for r in whole.get("held") or []]
        rows.append({"kind": "list", "as_of": _time(whole.get("as_of"), "as_of").isoformat(),
                     "held": held, "saved": stamp})
    known = _trades(_load(path)[0])
    for t in form.get("trades") or []:
        t = _row(t, TRADE, "trade")
        t["at"], t["id"] = _time(t["at"], "at").isoformat(), str(t["id"] or "").strip()
        if not t["id"]:
            raise ValueError(f"{t['symbol']}: the trade needs an id")
        for key, choices in (("side", ("buy", "sell")), ("account", ACCOUNTS), ("result", RESULTS), ("none_left", (True, False, None))):
            if t[key] not in choices:
                raise ValueError(f"{t['symbol']}: {key} is one of {', '.join(map(str, choices))}")
        old = known.get(t["id"])
        if not old or any(old[k] != t[k] for k in TRADE):
            rows.append({"kind": "trade", **t, "saved": stamp})
    rows.append({"kind": "check", "through": through.isoformat(), "problems": problems, "saved": stamp})
    paths.ensure(path.parent)
    with path.open("a", encoding="utf-8") as f:
        f.writelines(json.dumps(r) + "\n" for r in rows)
    return {"new_trades": sum(r["kind"] == "trade" for r in rows), "new_list": bool(whole)}


def _load(path: Path) -> tuple[list[dict], int]:
    """Every row that can be read, oldest first, and how many can't: a damaged line must not switch the others off."""
    if not path.exists():
        return [], 0
    rows, bad = [], 0
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            r = json.loads(line)
            if KINDS[r["kind"]] <= set(r):
                rows.append(r)
            else:
                bad += 1
        except (ValueError, KeyError, TypeError):
            bad += bool(line.strip())
    return rows, bad


def _trades(rows: list[dict]) -> dict[str, dict]:
    """{id: the trade as it was last sent}, in the order they were made."""
    last = {r["id"]: r for r in rows if r["kind"] == "trade"}
    return dict(sorted(last.items(), key=lambda kv: datetime.fromisoformat(kv[1]["at"])))


def _day(iso: str) -> date:
    return datetime.fromisoformat(iso).astimezone(guardrails.ET).date()


def state(today: date, logs: Path = paths.LOGS) -> dict:
    """Worked out from the rows: {"skip": {stock: why}, "until": {stock: last day or None}, "warnings": [...]}."""
    rows, bad = _load(logs / LOG.name)
    whole = next((r for r in reversed(rows) if r["kind"] == "list"), None)
    trades, held, ask = _trades(rows), {}, {}
    for h in (whole or {}).get("held", []):
        held[h["symbol"]] = h["of"]
    for t in trades.values():
        if whole and datetime.fromisoformat(t["at"]) <= datetime.fromisoformat(whole["as_of"]):
            continue  # the list already has it
        if t["side"] == "buy":
            held[t["symbol"]] = t["of"]
            ask.pop(t["symbol"], None)
        elif t["none_left"]:
            held.pop(t["symbol"], None)
            ask.pop(t["symbol"], None)
        elif t["none_left"] is None and t["symbol"] in held:
            ask[t["symbol"]] = _day(t["at"])
    skip: dict[str, str] = {}
    until: dict[str, date | None] = {}

    def add(sym: str, of: str | None, why: str, last: date | None) -> None:
        key = stock(sym, of)
        name = why if key == sym else f"{why} ({sym})"
        skip[key] = f"{skip[key]}; {name}" if key in skip else name
        until[key] = None if last is None or (key in until and until[key] is None) else max(last, until.get(key) or last)

    for s, of in sorted(held.items()):
        add(s, of, "you hold it", None)
    for t in trades.values():
        last = _day(t["at"]) + timedelta(days=WINDOW_DAYS)
        if t["side"] == "sell" and t["account"] != "ira" and t["result"] != "gain" and _day(t["at"]) <= today <= last:
            add(t["symbol"], t["of"], f"you sold it on {_day(t['at'])}, so not before {last + timedelta(days=1)}", last)
    for e in washlog.active(today, logs / washlog.LOG.name):
        last = date.fromisoformat(e["window_end"])
        add(e["symbol"], None, f"the bot sold it at a loss on {e['sold']}, so not before {last + timedelta(days=1)}", last)
    return {"skip": skip, "until": until, "warnings": _warnings(rows, bad, whole, ask, today)}


def _warnings(rows: list[dict], bad: int, whole: dict | None, ask: dict[str, date], today: date) -> list[str]:
    """What makes the list less than certain. The last good one stays in use, and the day's report says these."""
    out = []
    if bad:
        out.append(f"{bad} line(s) of {LOG.name} can't be read; the rest still counts")
    if not whole:
        out.append("no list of what you hold was ever saved, so only the sales that were read are skipped")
    elif (days := (today - _day(whole["as_of"])).days) > OLD_LIST_DAYS:
        out.append(f"your list of holdings is {days} days old: splits, transfers and reinvested dividends since then aren't in it")
    checks = [r for r in rows if r["kind"] == "check"]
    if checks:
        newest = max(checks, key=lambda r: datetime.fromisoformat(r["through"]))
        if (seen := _day(newest["through"])) < sessions.before(today):
            out.append(f"your trades were last read on {seen}: anything you bought or sold since isn't in the list")
        out += checks[-1]["problems"]
    out += [f"{s}: sold on {d}, but it isn't known whether any is left, so it's still skipped as held" for s, d in ask.items()
            if d + timedelta(days=WINDOW_DAYS) < today]
    return out


def why(symbol: str, today: date, logs: Path = paths.LOGS) -> str | None:
    """Why the bot shouldn't buy `symbol` today, or None."""
    return state(today, logs)["skip"].get(stock(symbol))


def among(symbols, today: date, logs: Path = paths.LOGS) -> dict[str, str]:
    """{symbol: why} for the ones to skip."""
    skip = state(today, logs)["skip"]
    return {s: skip[k] for s in symbols if (k := stock(s)) in skip}


def bought_since(symbol: str, first: date, logs: Path = paths.LOGS) -> date | None:
    """The owner's last buy of this stock on or after `first`, if one was read."""
    days = [_day(t["at"]) for t in _trades(_load(logs / LOG.name)[0]).values()
            if t["side"] == "buy" and stock(t["symbol"], t["of"]) == stock(symbol)]
    return max((d for d in days if d >= first), default=None)
