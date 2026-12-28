"""Claude Code hooks for the Robinhood MCP server (robinhood-trading).

pre:  PreToolUse. Read/preview tools, cancels and watchlist/alert/scan tools pass. place_equity_order is normalized and
      run through guardrails.window (regular session only, entries in the last hour) and guardrails.check. Everything
      else is denied or sent to the user (fail closed): an option order, an unknown tool, an unparseable order, or a
      crashing hook never gets through.
post: PostToolUse. Records every bid and ask from get_equity_quotes (paper.QUOTES): the paper account fills only at those, so
      nobody types a price. When it finds none, it keeps that answer (QUOTE_SAMPLE) and tells the session, which may
      then pass them. Records placed orders in private/state/ledger.jsonl, which the daily limits read, and each account's value
      from get_portfolio in private/state/account.json, which the percentage limits read.
      When get_equity_orders shows one of today's opening orders cancelled (or rejected)
      unfilled, it appends a release row, so the daily caps stop counting money that was never spent.
agent: PreToolUse on Bash and Read. The two agents that decide get the same facts and nothing else: they can run `fp facts`,
      `fp decide` and `fp news --text` (to open a read's source), not look at the other's answers or the logs. Every other
      session and agent passes.
ran:  SubagentStop and StopFailure (it ended on an error), for the two agents that decide. Logs which model each really ran on (strategy.ran_on). It never stops
      an agent: when it can't tell, the decision says so.
"""

import json
import re
import sys
from datetime import date, datetime
from pathlib import Path

from . import dailyloss, exits, guardrails, mine, paper, paths

LEDGER = paths.STATE / "ledger.jsonl"
ACCOUNT = paths.STATE / "account.json"
QUOTE_SAMPLE = paths.LOGS / "quote_sample.jsonl"  # one answer as it came

ORDER_TOOLS = {"place_equity_order"}
READ_PREFIXES = ("get_", "search", "review_", "preview_")
HARMLESS = {
    "add_to_watchlist", "remove_from_watchlist", "create_watchlist", "update_watchlist", "follow_watchlist", "unfollow_watchlist",
    "create_alert", "update_alert", "delete_alert", "mark_alerts_read",
    "create_scan", "update_scan_config", "update_scan_filters", "run_scan",
    "add_legend_indicator", "update_legend_indicator", "remove_legend_indicator", "set_legend_chart_settings",
}
ASK = {"exercise_option": "exercising an option moves real cash or shares; the user approves each one"}
DENY = {"place_crypto_order": "crypto is out of scope for this agent",
        "place_option_order": "options are out of scope: the strategy buys shares only"}


def classify(tool_name: str) -> str:
    """Sort a Robinhood MCP tool into order, deny, ask, cancel, read, harmless or unknown."""
    name = tool_name.rsplit("__", 1)[-1].lower()
    if name in ORDER_TOOLS:
        return "order"
    if name in DENY:
        return "deny"
    if name in ASK:
        return "ask"
    if name.startswith("cancel_"):
        return "cancel"
    if name.startswith(READ_PREFIXES):
        return "read"
    if name in HARMLESS:
        return "harmless"
    return "unknown"


def _num(v):
    return float(v) if v not in (None, "") else None


def normalize(tool: str, d: dict) -> dict:
    """Map place_equity_order's arguments onto guardrails' normalized order."""
    name = tool.rsplit("__", 1)[-1]
    if name != "place_equity_order":
        raise ValueError(f"{name} is not an order tool")
    side = str(d.get("side", "")).lower()
    if side not in ("buy", "sell") or not d.get("symbol"):
        raise ValueError("an order needs symbol and side buy/sell")
    typ = str(d.get("type", "")).lower()
    return {"symbol": d["symbol"].upper(), "side": side, "type": typ, "quantity": _num(d.get("quantity")),
            "limit_price": _num(d.get("limit_price")) if typ in ("limit", "stop_limit") else None,
            "dollar_amount": _num(d.get("dollar_amount"))}


def _rows_today() -> list[dict]:
    if not LEDGER.exists():
        return []
    today = date.today().isoformat()
    rows = [json.loads(line) for line in LEDGER.read_text().splitlines() if line.strip()]
    return [r for r in rows if r.get("date") == today]


def settle(rows: list[dict]) -> list[dict]:
    """Apply release rows: an opening order the broker finished unfilled drops out; a partial fill counts at
    its filled fraction of the cost."""
    filled = {r["order_id"]: r["filled_fraction"] for r in rows if r.get("tool") == "release"}
    out = []
    for r in rows:
        if r.get("tool") == "release":
            continue
        f = filled.get(r.get("order_id")) if r.get("order_id") else None
        if f is None:
            out.append(r)
        elif f > 0:
            out.append({**r, "cost_usd": round(r.get("cost_usd", 0) * f, 2)})
    return out


def ledger_today() -> list[dict]:
    """Today's orders as the daily caps count them: placed orders, less what the broker says never filled."""
    return settle(_rows_today())


# Final states with nothing (or only part) filled: the unfilled rest never cost anything.
UNFILLED_FINAL = {"cancelled", "rejected", "failed", "voided", "partially_filled_rest_cancelled"}


def releases(resp, rows: list[dict]) -> list[dict]:
    """Release rows for today's opening orders that an orders listing shows finished unfilled or part-filled.
    Only the broker's own order states release cap: a cancel request alone doesn't, since a fill can race it."""
    data = (_payload(resp) or {}).get("data")
    orders = data.get("orders") if isinstance(data, dict) else None
    if not isinstance(orders, list):
        return []
    opened = {r["order_id"] for r in rows if r.get("opening") and r.get("order_id") and r.get("tool") != "release"}
    done = {r.get("order_id") for r in rows if r.get("tool") == "release"}
    out = []
    for o in orders:
        if not isinstance(o, dict) or o.get("state") not in UNFILLED_FINAL:
            continue
        oid = str(o.get("id") or "")
        qty = _num(o.get("quantity"))
        got = _num(o.get("cumulative_quantity"))
        if oid not in opened or oid in done or not qty or got is None:
            continue
        out.append({"time": datetime.now().isoformat(timespec="seconds"), "date": date.today().isoformat(),
                    "tool": "release", "order_id": oid, "state": o["state"], "opening": False, "cost_usd": 0,
                    "filled_fraction": round(min(got / qty, 1.0), 6)})
        done.add(oid)
    return out


def _payload(resp):
    """The JSON object in an MCP tool response: a JSON string, a list of text blocks, or a dict."""
    if isinstance(resp, str):
        try:
            return _payload(json.loads(resp))
        except ValueError:
            return None
    if isinstance(resp, list):
        for x in resp:
            p = _payload(x.get("text") if isinstance(x, dict) and "text" in x else x)
            if p is not None:
                return p
        return None
    if isinstance(resp, dict):
        return _payload(resp["content"]) if "content" in resp and "data" not in resp else resp
    return None


def quotes(answer) -> dict[str, tuple[float, float]]:
    """{symbol: (bid, ask)} for every quote anywhere in a get_equity_quotes answer. One without both prices is left out."""
    if isinstance(answer, list):
        return {k: v for x in answer for k, v in quotes(x).items()}
    if not isinstance(answer, dict):
        return {}
    out = quotes(list(answer.values()))
    try:
        bid, ask = _num(answer["bid_price"]), _num(answer["ask_price"])
        if bid and ask and 0 < bid <= ask:
            out[answer["symbol"].upper()] = (bid, ask)
    except (KeyError, TypeError, ValueError, AttributeError):
        pass
    return out


def record_quotes(args: dict, resp) -> None:
    """After get_equity_quotes: keep what can be read. Nothing readable all day means the format isn't what `quotes` knows."""
    now = guardrails.now_et()
    got = quotes(_payload(resp))
    paper.record_quotes(got, now)
    if paths.ready(QUOTE_SAMPLE) and not (got and QUOTE_SAMPLE.exists()):
        paths.ensure(QUOTE_SAMPLE.parent)
        QUOTE_SAMPLE.write_text(json.dumps({"at": now.isoformat(timespec="seconds"), "asked": args, "read": len(got), "answer": resp},
                                           default=str)[:20_000] + "\n", encoding="utf-8")
    if not got and not paper.hook_reads(now):
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": (
            "fp: no bid and ask could be read from this answer, and none has been today. If it shows them, pass them on yourself "
            "until one is read: --quote SYMBOL=BID,ASK on `fp buy`, `sell`, `swap` and `exits --sell`. Tell the user about it.")}}))


def order_id(resp) -> str | None:
    """The placed order's id from the tool response, if there is one."""
    data = (_payload(resp) or {}).get("data")
    if not isinstance(data, dict):
        return None
    o = data.get("order") if isinstance(data.get("order"), dict) else data
    return str(o["id"]) if o.get("id") else None


def record_portfolio(args: dict, resp) -> None:
    """After get_portfolio: record the account's value for the daily loss stop and drawdown pause."""
    acct = str(args.get("account_number") or "")
    data = (_payload(resp) or {}).get("data") or {}
    value = _num(data.get("total_value"))
    if not acct or not value or not paths.ready(ACCOUNT):
        return  # (no private/ yet: nowhere to record before `fp init`)
    accounts = json.loads(ACCOUNT.read_text()) if ACCOUNT.exists() else {}
    accounts[acct] = dailyloss.record(accounts.get(acct), value, date.today().isoformat(),
                                      datetime.now().isoformat(timespec="seconds"))
    paths.ensure(ACCOUNT.parent)
    ACCOUNT.write_text(json.dumps(accounts, indent=2))


def account_value(account_number) -> float | None:
    """The account's value recorded today, or None (an older value doesn't count)."""
    if not ACCOUNT.exists():
        return None
    rec = json.loads(ACCOUNT.read_text()).get(str(account_number or ""))
    return rec["total_value"] if rec and rec.get("date") == date.today().isoformat() else None


def account_record(account_number) -> dict | None:
    """The recorded values (today's start, the peak) for an account, or None before the first get_portfolio."""
    if not ACCOUNT.exists():
        return None
    return json.loads(ACCOUNT.read_text()).get(str(account_number or ""))


def _decide(decision: str, reason: str) -> None:
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": decision,
        "permissionDecisionReason": f"fp guardrails: {reason}"}}))


def pre(event: dict) -> None:
    """PreToolUse: allow, ask about or deny one Robinhood tool call, failing closed.

    Orders are refused while paper trading is on; otherwise they must parse, fall in the trading window, pass
    the limits, have an exit plan on file for an entry, and clear the daily loss stop and drawdown pause."""
    tool, args = event.get("tool_name", ""), event.get("tool_input") or {}
    name = tool.rsplit("__", 1)[-1]
    kind = classify(tool)
    if kind in ("read", "cancel", "harmless"):
        return _decide("allow", f"{kind} tool")
    if kind == "deny":
        return _decide("deny", DENY[name])
    if kind == "ask":
        return _decide("ask", ASK[name])
    if kind == "unknown":
        return _decide("deny", f"unrecognized Robinhood tool {tool}; map it in fineprint/hook.py first")
    if paper.active():
        return _decide("deny", "paper trading is on (private/state/paper_account.json): the strategy "
                               "buys with `fp buy`; real orders stay off until the owner ends paper trading")
    try:
        order = normalize(tool, args)
    except Exception as e:
        return _decide("deny", f"could not parse order ({type(e).__name__}: {e}); refusing")
    ok, reason = guardrails.window(order, guardrails.now_et(), args.get("market_hours"))
    if not ok:
        return _decide("deny", reason)
    cfg = guardrails.load()
    ok, reason = guardrails.check(cfg, order, ledger_today(),
                                  account_value=account_value(args.get("account_number")))
    if ok and guardrails.is_opening(order) and (why := mine.why(order["symbol"], date.today())):
        ok, reason = False, f"{order['symbol']} is skipped for now: {why}"
    if ok and guardrails.is_opening(order) and not exits.has_entry_plan(order["symbol"]):
        ok, reason = False, (f"no exit plan for {order['symbol']}; nothing is bought without one")
    if ok and guardrails.is_opening(order):
        ok, why = dailyloss.check(account_record(args.get("account_number")), date.today().isoformat(),
                                  cfg["limits"].get("max_daily_loss_pct", dailyloss.DEFAULT_PCT))
        reason = reason if ok else why
    _decide("allow" if ok else "deny", reason)


def post(event: dict) -> None:
    """PostToolUse: record portfolio values, release unfilled orders from the daily count, and log every order
    placed to the ledger."""
    tool, args = event.get("tool_name", ""), event.get("tool_input") or {}
    name = tool.rsplit("__", 1)[-1]
    if name == "get_portfolio":
        return record_portfolio(args, event.get("tool_response"))
    if name == "get_equity_quotes":
        return record_quotes(args, event.get("tool_response"))
    if name == "get_equity_orders":
        if not paths.ready(LEDGER):
            return
        rows = releases(event.get("tool_response"), _rows_today())
        if rows:
            with open(LEDGER, "a") as f:
                f.writelines(json.dumps(r) + "\n" for r in rows)
        return
    if classify(tool) != "order" or not paths.ready(LEDGER):
        return  # (no private/ yet: pre refuses every order until `fp init`, so there's nothing to count)
    # The ledger is synced through git, so rows carry only what the daily caps need: no account number and
    # no raw response.
    entry = {"time": datetime.now().isoformat(timespec="seconds"), "date": date.today().isoformat(),
             "tool": tool.rsplit("__", 1)[-1], "order_id": order_id(event.get("tool_response"))}
    try:
        order = normalize(tool, args)
        entry["symbol"], entry["side"] = order["symbol"], order["side"]
        entry["opening"] = guardrails.is_opening(order)
        entry["cost_usd"] = guardrails.cost(order) if entry["opening"] else 0
    except Exception as e:
        entry["opening"], entry["parse_error"] = True, str(e)  # count it against the daily cap anyway
    paths.ensure(LEDGER.parent)
    with open(LEDGER, "a") as f:
        f.write(json.dumps(entry, default=str) + "\n")


# One fp command, from the repo's folder or with a cd first, and at most one quoted heredoc for the answer.
DECIDER_COMMAND = re.compile(r"(cd \S+ && )?uv run fp (facts|decide|news --text)\b[^\n;|&<>`$()]*"
                             r"(<<-?\s*'(\w+)'[^\n;|&<>`$()]*\n.*\n\4)?\s*", re.S)


def agent(event: dict) -> None:
    """Refuse what the two deciding agents have no business opening."""
    from . import strategy

    if event.get("agent_type") not in strategy.AGENTS:
        return
    args = event.get("tool_input") or {}
    if event.get("tool_name") == "Bash":
        # what's in quotes can't start another command (a link's & is fine), and 2>&1 only merges the output
        first, *rest = str(args.get("command", "")).strip().split("\n", 1)
        first = re.sub(r'(?<!<<)(?<!<< )\'[^\']*\'|"[^"$`\\]*"', "x", first.replace("2>&1", ""))
        ok = DECIDER_COMMAND.fullmatch("\n".join([first, *rest]))
    else:
        path = Path(str(args.get("file_path", "")))
        # a long answer from fp comes back as a file in tool-results
        ok = path.parts[-3:] == (".claude", "agents", "decider.md") or path.parent.name == "tool-results"
    if not ok:
        _decide("deny", "you decide from the facts alone. Run `uv run fp facts`, `uv run fp decide <<'EOF'` or `uv run fp news "
                        "--text URL` for a source the facts name, one plain command at a time. For a fact that's missing, say so "
                        "in `open_question`. The decider's instructions, `.claude/agents/decider.md`, open with the Read tool")


def ran(event: dict) -> None:
    """Log the models a finished agent's replies came from, as its transcript names them. The event's own `model` is only
    the one that was asked for, so it's not used."""
    from . import strategy

    agent = strategy.RENAMED.get(event.get("agent_type"), event.get("agent_type"))
    if agent not in strategy.AGENTS:
        return
    models = set()
    try:
        path = event.get("agent_transcript_path") or (  # an agent that ended on an error doesn't come with its path
            Path(event["transcript_path"]).with_suffix("") / "subagents" / f"agent-{event['agent_id']}.jsonl")
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            if row.get("type") == "assistant":
                models.add(row["message"].get("model"))
    except (KeyError, OSError, ValueError):
        pass  # no transcript to read: the decision then shows no model
    # "<synthetic>" is Claude Code's own error text, not a model
    strategy.ran_on(agent, sorted(m for m in models if m and not m.startswith("<")), guardrails.now_et())


def main(stage: str) -> None:
    """Entry point for the Claude Code hooks: read the event from stdin and run the pre or post stage."""
    event = json.load(sys.stdin)
    if stage == "pre":
        try:
            pre(event)
        except Exception as e:  # any bug denies the call rather than letting it through
            _decide("deny", f"hook error {type(e).__name__}: {e}")
    elif stage == "agent":
        agent(event)
    elif stage == "ran":
        ran(event)
    else:
        post(event)
