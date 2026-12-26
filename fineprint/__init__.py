"""fine-print: the tools a Claude Code session uses to trade catalysts on Robinhood through its MCP server.

Claude reads the news and filings behind each stock in play and fills a fixed form (a read); code decides.

  news      recent SEC filings and news headlines for a ticker, or one document as text (--text URL)
  read      save a catalyst read (the form), show one, or list a day's
  gate      run a saved read through a strategy's entry rules (any FAIL: no trade)
  orb       the opening-range breakout order: entry stop-limit, stop, target and size
  calibrate do the reads' scores predict anything? reads and their trades' P/L by score
  overnight where a gap formed (by 4 AM ET or pre-market) and the overnight volume, for the read
  fades     do gaps bigger than their news fade? a simulated same-day short per read (no orders)
  ah        the after-hours entry test (paper only, no orders): log an evening candidate, simulate, compare
  vwap      a second entry for passing reads with no 9:30 breakout: back above VWAP, simulated (no orders)
  shadow    five simulated buys at the open a day, the day's top reads whatever the gate said (no orders)
  books     four strategies side by side on simulated money, each against SPY and its own control (no orders)
  replay    steady and bounce on past prices, to rule out what never worked (run by hand, no orders): fetch, steady, bounce
  scan      merge a scan's pages (200 rows each), say when it's short, and why each dropped name was skipped
  rank      rank the pre-market gappers by this morning's volume against a normal day (the 15 to read)
  opt       the option for a pick (options only): implied vs expected move, a call, a debit spread or none
  winprob   the win-chance log (paper only): a forecast per shortlisted pick, scored by Brier once it closes
  graveyard rejected and retired setups with the rule and reason, the setup drawdown stop's status, revive (owner)
  quant     the five quant checks on each setup's paper record: luck, tries, edge, size, sealed test (read-only)
  research  technicals + fundamentals for one or more tickers (Yahoo)
  check     dry-run an order (JSON) through the exact PreToolUse hook
  blocks    blocked symbols, logged wash-sale windows, limits and today's orders
  wash      log a loss exit and its 30-day wash-sale window (logging only), or list them
  monitor   the watcher: polls quotes between exit checks and exits when a level is crossed
  journal   log a decision (trade, skip, exit) citing the read behind it
  record    track record: realized P/L, win rate by confidence and type (--readme updates private/README.md)
  preflight pre-trade checklist: every mechanical entry rule, before plan add
  size      shares (or contracts) for a fixed % risk of the account
  plan      exit plans: add before entry, raise-stop as it works, close after exit, list
  exits     open plans vs price: STOP_HIT/TARGET_HIT/AT_1R/EARNINGS_SOON/TIME_STOP
  lock      one machine at a time: acquire|refresh|release|status the session lock
  peak      drawdown baseline: show, or reset (owner only)
  init      set up private/ (your limits, reads, journal, plans); --github, --clone, --check
  sync      commit private/, then pull and push it when it has a remote (and publish closed paper trades, if set)
  site      publish closed paper trades to a website's ingest API (on only with INGEST_TOKEN): status|push
  paper     paper trading: a simulated account that takes the orders instead of Robinhood
  hook      (used by Claude Code hooks) pre|post
"""

import argparse
import json
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path

from . import paths

LOG_DIR = paths.LOGS


def out(obj) -> None:
    """Print a result as indented JSON."""
    print(json.dumps(obj, indent=2, default=str))


def cmd_research(args) -> None:
    """`fp research`: technicals and fundamentals for each ticker, with any block or wash-sale window on it."""
    from . import guardrails, market, washlog

    blocks = guardrails.active_blocks(guardrails.load(), date.today())
    windows = washlog.warnings()
    results = []
    for sym in args.symbols:
        sym = sym.upper().lstrip("$")
        r = {"symbol": sym}
        if sym in blocks:
            r["wash_sale_blocked"] = blocks[sym]
        if sym in windows:
            r["wash_sale_window"] = windows[sym]
        try:
            r["technicals"] = market.technicals(sym)
            r["fundamentals"] = market.fundamentals(sym)
        except Exception as e:
            r["error"] = f"{type(e).__name__}: {e}"
        results.append(r)
    out(results)


def cmd_check(args) -> None:
    """Dry-run the exact PreToolUse hook (limits, exit plan, daily loss stop) on an order."""
    import io
    from contextlib import redirect_stdout
    from . import hook

    order_args = json.loads(args.order_json)
    buf = io.StringIO()
    with redirect_stdout(buf):
        try:
            hook.pre({"tool_name": f"mcp__robinhood-trading__{args.tool}", "tool_input": order_args})
        except Exception as e:  # what hook.main does: any error denies
            hook._decide("deny", f"hook error {type(e).__name__}: {e}")
    decision = json.loads(buf.getvalue())["hookSpecificOutput"]
    ok = decision["permissionDecision"] == "allow"
    try:
        normalized = hook.normalize(args.tool, order_args)
    except Exception:
        normalized = None
    out({"ok": ok, "reason": decision["permissionDecisionReason"], "normalized": normalized})
    sys.exit(0 if ok else 1)


def cmd_preflight(args) -> None:
    """`fp preflight`: the pre-trade checklist for one candidate; exits 1 if any check fails."""
    from functools import lru_cache
    from . import exits, guardrails, hook, market, preflight, record

    cfg = guardrails.load()
    c = preflight.Candidate(args.symbol, args.price, args.stop, args.target, args.source, args.strategy,
                            new_setup=args.new_setup)
    ctx = preflight.Context(
        today=date.today(), blocks=guardrails.active_blocks(cfg, date.today()),
        plans=exits.open_plans(exits.load()), journal=record.load(),
        opened_today=sum(1 for r in hook.ledger_today() if r.get("opening")),
        max_new_per_day=cfg["limits"].get("max_new_positions_per_day", 3),
        earnings=lru_cache(None)(market.next_earnings),
        sector=lru_cache(None)(lambda s: market.fundamentals(s).get("sector")))
    checks = preflight.evaluate(c, ctx)
    for ch in checks:
        print(f"{'PASS' if ch['ok'] else 'FAIL'}  {ch['check']:<16} {ch['detail']}")
    failed = [ch["check"] for ch in checks if not ch["ok"]]
    print(f"\n{'all checks pass' if not failed else 'FAILED: ' + ', '.join(failed)}")
    sys.exit(1 if failed else 0)


def cmd_read(args) -> None:
    """`fp read`: save a read, show one, or list a day's."""
    from . import reads

    try:
        if args.action == "add":
            text = Path(args.file).read_text(encoding="utf-8") if args.file else sys.stdin.read()
            form = json.loads(text)
            if not isinstance(form, dict):
                sys.exit("refused: the read must be one JSON object (the form), not a list or a value")
            if args.symbol and str(form.get("ticker", "")).upper() != args.symbol.upper():
                sys.exit(f"refused: the form's ticker {form.get('ticker')!r} isn't {args.symbol.upper()}")
            day = date.fromisoformat(args.date) if args.date else None
            measured = None
            if not reads.validate(form):  # measure only a form that will save; logging only, never refuses a read
                from . import market
                measured = market.trend(str(form["ticker"]), day or date.today())
            out(reads.save(form, day, replace=args.replace, trend=measured))
        elif args.action == "show":
            day = args.date or date.today().isoformat()
            out(reads.load(f"{day}/{args.symbol.upper()}"))
        else:
            day = args.date or date.today().isoformat()
            out([{"id": r["id"], "catalyst": r["catalyst_type"], "materiality": r["materiality"],
                  "gap_fits_news": r["gap_fits_news"], "challenge": r["challenge"]["verdict"]}
                 for r in reads.all_reads(since=day) if r["id"].startswith(day)])
    except (ValueError, json.JSONDecodeError) as e:
        sys.exit(f"refused: {e}")


def cmd_gate(args) -> None:
    """`fp gate`: a saved read against a strategy's entry rules; exits 1 on any failure."""
    from . import gate, reads

    try:
        r = reads.load(f"{args.date or date.today().isoformat()}/{args.symbol.upper()}")
        checks = gate.evaluate(r, args.strategy)
    except ValueError as e:
        sys.exit(f"refused: {e}")
    for ch in checks:
        print(f"{'PASS' if ch['ok'] else 'FAIL'}  {ch['check']:<14} {ch['detail']}")
    failed = [ch["check"] for ch in checks if not ch["ok"]]
    print(f"\n{r['id']}: " + ("passes " + args.strategy if not failed else "FAILED: " + ", ".join(failed)))
    sys.exit(1 if failed else 0)


def cmd_orb(args) -> None:
    """`fp orb`: the opening-range levels (trigger, limit, stop, target) and a share size, which the
    options-only cycle ignores."""
    from . import gate

    try:
        o = gate.orb(args.high, args.low, args.account, args.pct or gate.sizing.SHARE_RISK_PCT,
                     max_cost=order_cap(args.account) if args.account else None)
    except ValueError as e:
        sys.exit(f"refused: {e}")
    out({"symbol": args.symbol.upper(), **o})


def cmd_news(args) -> None:
    """`fp news`: recent filings and headlines for a ticker, or one document as text."""
    from . import news

    news.load_env()
    if args.text:
        try:
            print(news.document(args.text))
        except Exception as e:
            sys.exit(f"failed: {type(e).__name__}: {e}")
        return
    if not args.symbol:
        sys.exit("refused: pass a symbol, or --text URL")
    out(news.gather(args.symbol, args.hours))


def cmd_calibrate(args) -> None:
    """`fp calibrate`: do the reads' scores line up with their trades' results?"""
    from . import gate, reads, record

    out(reads.calibration(reads.all_reads(since=args.since), record.load(), verdict=gate.passes))


def cmd_overnight(args) -> None:
    """`fp overnight`: where a gap formed and its overnight volume, for the read."""
    from . import overnight

    day = date.fromisoformat(args.date) if args.date else date.today()
    bars, source = overnight.fetch(args.symbol, day)
    out({"overnight": overnight.measure(bars, day, args.price, args.gap_pct, source)})


def cmd_fades(args) -> None:
    """`fp fades`: log simulated same-day shorts for a day's reads, or summarize them."""
    from . import fades

    if args.summary:
        lo, hi = args.date or args.since or "", args.date or "9999-12-31"
        out(fades.summary([r for r in fades.load() if lo <= r["date"] <= hi]))
        return
    today = date.today().isoformat()
    out(fades.run(args.date or args.since or today, args.date or today))


def cmd_shadow(args) -> None:
    """`fp shadow`: log the day's five shadow trades (simulated buys at the open), or summarize them."""
    from . import shadow

    if args.summary:
        lo, hi = args.date or args.since or "", args.date or "9999-12-31"
        out(shadow.summary([r for r in shadow.load() if lo <= r["date"] <= hi]))
        return
    today = date.today().isoformat()
    out(shadow.run(args.date or args.since or today, args.date or today))


def cmd_outcomes(args) -> None:
    """`fp outcomes`: log what each read's stock did next, or ask whether the reads predicted it."""
    from . import outcomes, reads

    if args.summary:
        out(outcomes.summary([r for r in outcomes.load() if r["date"] >= (args.since or "")], reads.all_reads()))
        return
    out(outcomes.run(args.since or ""))


def cmd_books(args) -> None:
    """`fp books`: log a big drop (drop), SPY's dealer gamma (gamma), a session for every book (run), or compare them."""
    from zoneinfo import ZoneInfo

    from . import books, dealergamma

    now = datetime.now(ZoneInfo("America/New_York"))
    try:
        if args.action == "drop":
            from . import guardrails, scan

            sym = args.symbol.upper()
            blocked = scan.blocked_symbols(guardrails.active_blocks(guardrails.load(), now.date()), [sym])
            if sym in blocked:
                sys.exit(f"refused: {sym} is blocked: {blocked[sym]}")
            out(books.add_drop(args.symbol, args.move, args.news, args.why, now, args.source or []))
        elif args.action == "gamma":
            out(dealergamma.snapshot(now))
        elif args.action == "run":
            out(books.run(now, args.date))
        else:
            out(books.summary(books.load()))
    except (ValueError, FileNotFoundError) as e:
        sys.exit(f"refused: {e}")


def cmd_replay(args) -> None:
    """`fp replay`: download past drops and their news (fetch), or replay a strategy book on past prices."""
    from . import replay, replaydata

    data = Path(args.data) if args.data else replaydata.DATA
    try:
        if args.action == "fetch":
            out(replaydata.download(data, Path(args.listing) if args.listing else None))
        else:
            out(replay.run(args.action, args.final, data))
    except replaydata.Quiet as e:
        sys.exit(f"paused: {e}")
    except (ValueError, OSError) as e:
        sys.exit(f"stopped: {type(e).__name__}: {e}")


def cmd_vwap(args) -> None:
    """`fp vwap`: log simulated VWAP second entries for a day's reads, or summarize them."""
    from . import vwapentry

    if args.summary:
        lo, hi = args.date or args.since or "", args.date or "9999-12-31"
        out(vwapentry.summary([r for r in vwapentry.load() if lo <= r["date"] <= hi]))
        return
    today = date.today().isoformat()
    out(vwapentry.run(args.date or args.since or today, args.date or today))


def cmd_scan(args) -> None:
    """`fp scan`: merge a scan's pages and report what's kept, what's missing and why names were skipped."""
    from . import guardrails, scan, scanrank

    def load(f):
        data = json.loads(Path(f).read_text(encoding="utf-8"))
        return data if isinstance(data, list) else [data]

    try:
        pages = [scan.page(a, after_hours=args.after_hours) for f in args.file for a in load(f)]
        exclude = {r["symbol"] for f in args.not_in or [] for a in load(f) for r in scan.page(a)["rows"]}
        caps = {}
        for f in args.caps or []:
            caps.update(scan.caps_from(scanrank.rows_from(json.loads(Path(f).read_text(encoding="utf-8")))))
        active = guardrails.active_blocks(guardrails.load(), date.today())
    except (ValueError, OSError) as e:
        sys.exit(f"refused: {e}")
    syms = [r["symbol"] for p in pages for r in p["rows"]]
    stale = {s.strip().upper() for s in (args.stale or "").split(",") if s.strip()}
    out(scan.run(pages, min_cap_b=args.min_cap_b, blocked=scan.blocked_symbols(active, syms), caps=caps,
                 exclude=exclude, stale=stale))


def cmd_rank(args) -> None:
    """`fp rank`: rank the gappers by this morning's volume against a normal day."""
    from . import scanrank

    try:
        text = Path(args.file).read_text(encoding="utf-8") if args.file else sys.stdin.read()
        rows = scanrank.rows_from(json.loads(text))
        day = date.fromisoformat(args.date) if args.date else date.today()
    except (ValueError, OSError) as e:
        sys.exit(f"refused: {e}")
    out(scanrank.rank(rows, day, args.top))


def cmd_opt(args) -> None:
    """`fp opt`: pick the option for a read (a call, a debit spread or none), or summarize past picks."""
    from . import gate, guardrails, options, record, reads

    if args.action == "summary":
        rows = [r for r in options.load() if r["date"] >= (args.since or "")]
        out(options.summary(rows, record.load()))
        return
    try:
        day = date.fromisoformat(args.date) if args.date else date.today()
        rid = reads.read_id(args.symbol, day)
        read = reads.load(rid)
        if not gate.passes(read):
            sys.exit(f"refused: {rid} doesn't pass the gate (`fp gate {args.symbol.upper()}`)")
        chain = json.loads(Path(args.chain).read_text(encoding="utf-8"))
        lim = guardrails.load()["limits"]
        res = options.pick(read, chain, args.spot, args.stop, args.account, lim["max_option_premium_pct"],
                           lim["min_option_dte"], today=day)
    except (ValueError, KeyError, json.JSONDecodeError, OSError) as e:
        sys.exit(f"refused: {e}")
    if not args.no_log:
        options.log(res, rid)
    out(res)


def cmd_winprob(args) -> None:
    """`fp winprob`: log a pre-trade win chance, or score the forecasts."""
    from . import paper, record, winprob

    if args.action == "summary":
        rows = [r for r in winprob.load() if r["date"] >= (args.since or "")]
        out(winprob.summary(rows, record.load()))
        return
    if not paper.active():
        sys.exit("refused: the win-chance log is paper only, and paper trading isn't on")
    try:
        day = date.fromisoformat(args.date) if args.date else date.today()
        out(winprob.add(args.symbol, day, args.p, args.why or ""))
    except ValueError as e:
        sys.exit(f"refused: {e}")


def cmd_quant(args) -> None:
    """`fp quant`: the five quant checks on each setup's closed paper trades. Reads only; writes nothing."""
    from . import books, dailyloss, graveyard, guardrails, paper, quant, record, shadow, winprob

    try:
        st = paper.load()
    except ValueError as e:
        sys.exit(f"refused: {e}")
    try:
        lim = guardrails.load()["limits"]
        max_dd = float(lim.get("max_drawdown_pct", dailyloss.DEFAULT_DRAWDOWN_PCT))
    except FileNotFoundError:
        max_dd = dailyloss.DEFAULT_DRAWDOWN_PCT
    before = {}
    for item in args.before or []:
        setup, _, value = item.partition("=")
        try:
            before[graveyard.name(setup)] = float(value)
        except ValueError:
            sys.exit(f"refused: --before takes SETUP=VALUE (the earlier test's result, any unit), not {item!r}")
    shadow_counts = {}
    for idea, fname in quant.SHADOW_LOGS.items():
        f = LOG_DIR / fname
        shadow_counts[idea] = sum(1 for line in f.read_text(encoding="utf-8").splitlines() if line.strip()) if f.exists() else 0
    shadow_counts.update(books.counts(books.load()))
    journal = record.load()
    since = args.since or st["started"][:10]
    shadow_rows = [r for r in shadow.load() if r["date"] >= since]
    rep = quant.report(journal, graveyard.load(), shadow_counts, st["starting_cash"], max_dd,
                       since=since, cost_pct=args.cost_pct, before=before,
                       extra_tries=args.extra_tries, runs=args.runs, winprob=winprob.summary(winprob.load(), journal),
                       trend=args.by_trend, shadow_trades=shadow.summary(shadow_rows))
    if args.json:
        out(rep)
    else:
        print(quant.render(rep))


def cmd_graveyard(args) -> None:
    """`fp graveyard`: bury a rejected or retired setup, check one before testing it again, list them, show the
    setup drawdown stop, or (owner only) revive one."""
    from . import exits, graveyard, guardrails, paper, record, setupstop

    try:
        if args.action == "add":
            out(graveyard.add(args.setup, args.kind, args.rule or "", args.reason or "", args.evidence))
        elif args.action == "revive":
            out(graveyard.revive(args.setup, args.reason or ""))
        elif args.action == "check":
            out(graveyard.check(args.setup, graveyard.load()))
        elif args.action == "setups":
            if not paper.active():
                sys.exit("refused: the setup drawdown stop is paper only, and paper trading isn't on")
            st, journal, rows = paper.load(), record.load(), graveyard.load()
            names = {graveyard.name(t) for e in journal if e.get("action") == "trade" and e.get("paper")
                     for t in record.tags(e)}
            names |= {graveyard.name(t) for p in exits.open_plans(exits.load()) for t in record.tags(p)}
            names |= {r["setup"] for r in rows}
            cfg = guardrails.load()
            out([setupstop.status(n, cfg, journal, rows, st["starting_cash"], st["started"]) for n in sorted(names)])
        else:
            out(graveyard.summary(graveyard.load()))
    except ValueError as e:
        sys.exit(f"refused: {e}")


def next_weekday(day: date) -> date:
    """The next Monday-to-Friday date after `day` (holidays aren't known)."""
    from datetime import timedelta

    day += timedelta(days=1)
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return day


def cmd_ah(args) -> None:
    """`fp ah`: the after-hours entry test (paper only): add a candidate, run the simulation, or summarize."""
    from . import afterhours, paper, reads, record

    if args.action == "run":
        out(afterhours.run())
        return
    if args.action == "summary":
        rows = [r for r in afterhours.rows() if r["read_day"] >= (args.since or "")]
        out(afterhours.summary(rows, record.load()))
        return
    if not paper.active():
        sys.exit("refused: the after-hours entry is a paper-only test, and paper trading isn't on")
    try:
        news_at = datetime.fromisoformat(args.news_at)
        day = date.fromisoformat(args.date) if args.date else next_weekday(date.today())
        read = reads.load(reads.read_id(args.symbol, day))
        account = args.account or paper.value(paper.load())
        out(afterhours.add(read, news_at, account, order_cap(account)))
    except ValueError as e:
        sys.exit(f"refused: {e}")


def cmd_lock(args) -> None:
    """`fp lock`: acquire, refresh, release or show the one-machine session lock."""
    from . import lock

    if args.action == "acquire":
        try:
            out(lock.acquire())
        except ValueError as e:
            sys.exit(f"refused: {e}")
    elif args.action == "release":
        out(lock.release())
    elif args.action == "refresh":
        out(lock.refresh())
    else:
        out({"machine": lock.machine(), "lock": lock.read()})


def cmd_peak(args) -> None:
    """Show the drawdown baseline, or (owner only) reset it after reviewing a drawdown pause."""
    from . import dailyloss, hook

    accounts = json.loads(hook.ACCOUNT.read_text()) if hook.ACCOUNT.exists() else {}
    if args.action == "reset":
        accounts = {a: dailyloss.reset_peak(r) for a, r in accounts.items() if r.get("total_value")}
        hook.ACCOUNT.write_text(json.dumps(accounts, indent=2))
    out({a: {k: r.get(k) for k in ("date", "total_value", "start_value", "peak_value")} for a, r in accounts.items()})


def order_cap(account: float) -> float | None:
    """The hook's per-order dollar cap for this account value, or None without a guardrails.toml."""
    from . import guardrails

    if not guardrails.CONFIG.exists():
        return None
    try:
        return guardrails.limit(guardrails.load()["limits"], "order", account)
    except ValueError:
        return None


def cmd_size(args) -> None:
    """`fp size`: shares or contracts for a fixed % risk of the account."""
    from . import sizing

    try:
        if args.option_cost is not None:
            out(sizing.option_contracts(args.account, args.option_cost, args.pct or sizing.OPTION_RISK_PCT))
        elif args.entry is not None and args.stop is not None:
            out(sizing.shares(args.account, args.entry, args.stop, args.pct or sizing.SHARE_RISK_PCT,
                              max_cost=order_cap(args.account)))
        else:
            sys.exit("refused: pass --option-cost, or --entry and --stop")
    except ValueError as e:
        sys.exit(f"refused: {e}")


def cmd_blocks(args) -> None:
    """`fp blocks`: blocked symbols, wash-sale windows, the limits and today's orders."""
    from . import guardrails, hook, washlog

    cfg = guardrails.load()
    accounts = json.loads(hook.ACCOUNT.read_text()) if hook.ACCOUNT.exists() else {}
    dollars = {}
    for acct in accounts:
        try:
            dollars[acct] = {n: guardrails.limit(cfg["limits"], n, hook.account_value(acct))
                             for n in ("order", "option_premium", "daily_deployed")}
        except ValueError as e:
            dollars[acct] = str(e)
    out({"active_blocks": guardrails.active_blocks(cfg, date.today()), "wash_sale_windows": washlog.active(),
         "limits": cfg["limits"],
         "account_values": accounts, "dollar_limits_today": dollars, "today_ledger": hook.ledger_today()})


def cmd_plan(args) -> None:
    """`fp plan`: add, raise the stop on, close or list exit plans."""
    from . import exits

    try:
        if args.action == "add":
            out(exits.add(args.symbol, args.asset, args.direction, args.stop, args.target, args.thesis,
                          args.expiration, args.premium_stop, price=args.price, existing=args.existing))
        elif args.action == "close":
            out(exits.close(args.symbol, args.reason))
        elif args.action == "raise-stop":
            out(exits.raise_stop(args.symbol, args.stop))
        else:
            out(exits.open_plans(exits.load()))
    except ValueError as e:
        sys.exit(f"refused: {e}")


def cmd_monitor(args) -> None:
    """`fp monitor`: run the watcher, or report its stats."""
    from . import monitor

    if args.stats:
        out(monitor.stats(since=args.since))
        return
    monitor.run(args.minutes, args.interval, args.close, emit=lambda line: print(line, flush=True),
                log_path=monitor.LOG)


def cmd_exits(args) -> None:
    """`fp exits`: the exit check on every open plan."""
    from . import exits

    prices = dict((k, float(v)) for k, v in (p.split("=") for p in args.price))
    out(exits.check(prices))


def cmd_wash(args) -> None:
    """`fp wash`: log a loss exit's wash-sale window, or list them."""
    from . import washlog

    if args.action == "list":
        return out(washlog.load() if args.all else washlog.active())
    try:
        out(washlog.add(args.symbol, args.loss, args.date, args.asset, args.contract, args.note))
    except ValueError as e:
        sys.exit(f"refused: {e}")


def check_source(action: str, source: str, symbol: str, load=None) -> None:
    """A trade or skip cites the saved read behind it ("read:YYYY-MM-DD/SYMBOL", for this symbol); an exit may cite
    nothing."""
    from . import reads

    rid = reads.cited(source)
    if action in ("trade", "skip") and not rid:
        raise ValueError("--source must cite the read behind this decision: read:YYYY-MM-DD/SYMBOL (`fp read list`)")
    if rid:
        r = (load or reads.load)(rid)  # ValueError when it isn't saved
        if r.get("ticker") != symbol.upper():
            raise ValueError(f"{rid} is a read on {r.get('ticker')}, not {symbol.upper()}")


def cmd_journal(args) -> None:
    """`fp journal`: log a trade, skip or exit, citing the read behind it."""
    try:
        check_source(args.action, args.source, args.symbol)
    except ValueError as e:
        sys.exit(f"refused: {e}")
    if args.action == "trade" and not args.type:
        sys.exit("refused: a trade entry needs --type (shares, call, put or spread) for the track record")
    try:
        paths.ensure(LOG_DIR)
    except FileNotFoundError as e:
        sys.exit(f"refused: {e}")
    entry = {"time": datetime.now().isoformat(timespec="seconds"), "symbol": args.symbol.upper(),
             "action": args.action, "confidence": args.confidence, "thesis": args.thesis,
             "source": args.source}
    if args.action == "trade":
        entry["type"] = args.type
    from . import paper
    if paper.active():
        entry["paper"] = True
    if args.action == "exit" and args.pnl is not None:
        entry["pnl"], entry["pnl_pct"] = round(args.pnl, 2), args.pnl_pct
    with open(LOG_DIR / "journal.jsonl", "a") as f:
        f.write(json.dumps(entry) + "\n")
    out(entry)


def cmd_record(args) -> None:
    """`fp record`: the track record, optionally written into private/README.md."""
    from . import exits, paper, record

    entries, plans = record.load(), exits.load()
    if paper.active():
        st = paper.summary(paper.load())
        s = record.summarize([e for e in entries if e.get("paper")], plans)
        live = record.summarize([e for e in entries if not e.get("paper")], plans)
        if args.readme:
            record.write_readme(record.render(s, args.account_value or st["value"], paper=st)
                                + "\n\n<details>\n<summary>Live trades before paper trading</summary>\n\n"
                                + record.render(live, header=False) + "\n\n</details>")
        out({"paper": {**s, "account": st}, "live": live})
        return
    s = record.summarize(entries, plans)
    if args.readme:
        record.write_readme(record.render(s, args.account_value))
    out(s)


def cmd_paper(args) -> None:
    """`fp paper`: start, show, check fills in, place orders in or cancel orders in the paper account."""
    from . import init, lock, paper

    try:
        quotes = paper.parse_quotes(args.quote)
        # paper_account.json syncs through git: only the machine running the day writes it, or two copies conflict.
        # Pull first, so the lock and the account checked here are the latest pushed, not this disk's old copy.
        writes = args.action not in ("status", "costs") or bool(quotes)
        if writes and init.remote(paths.PRIVATE):
            try:
                init.sync("", pull_only=True)
            except ValueError as e:
                # Two writers (a conflict, or local changes the pull would overwrite) must stop for the user; a
                # network or GitHub hiccup must never stop paper stops and exits.
                if init.two_writers(str(e)):
                    sys.exit(f"refused: {e}")
                print(f"warning: couldn't pull private/ first ({e}); going on with this machine's copy",
                      file=sys.stderr)
        if writes and (why := lock.held_elsewhere()):
            sys.exit(f"refused: {why}; the paper account is written only by the machine that holds it "
                     "(`fp paper status` without quotes still reads it)")
        if args.action == "start":
            out(paper.start(args.cash, restart=args.restart))
        elif args.action == "order":
            out(paper.order(args.key, args.side, args.qty, args.type, args.limit, args.stop, quotes))
        elif args.action == "cancel":
            out(paper.cancel(args.key))
        elif args.action == "costs":
            from . import monitor

            out(paper.costs(paper.load(), monitor.level_events()))
        elif args.action == "check":
            out(paper.check(quotes, lows=None if args.no_bars else paper.yahoo_lows,
                            highs=None if args.no_bars else paper.yahoo_highs))
        else:
            out(paper.status(quotes))
    except ValueError as e:
        sys.exit(f"refused: {e}")


def cmd_init(args) -> None:
    """`fp init`: set up or check private/."""
    from . import init

    try:
        if args.fresh:
            out(init.fresh(args.cash))
        else:
            out(init.status() if args.check else init.init(args.clone, args.github))
    except (ValueError, OSError) as e:
        sys.exit(f"refused: {e}")
    except subprocess.CalledProcessError as e:
        sys.exit(f"failed: {' '.join(e.cmd)}\n{e.stderr or ''}")


def cmd_sync(args) -> None:
    """`fp sync`: commit private/ and pull and push it when it has a remote, then publish closed paper trades."""
    from . import init

    try:
        res = init.sync(args.message, args.pull)
    except ValueError as e:
        sys.exit(f"refused: {e}")
    if (published := _publish()) is not None:
        res["site"] = published
    out(res)


def _publish() -> dict | None:
    """Closed paper trades to the website, when INGEST_TOKEN is set (else None). Never stops a sync."""
    from . import site

    if not site.config():
        return None
    try:
        return site.push()
    except Exception as e:  # a broken paper file or sent log must not break a sync
        return {"error": f"{type(e).__name__}: {e}"}


def cmd_site(args) -> None:
    """`fp site`: what would be published (status) or publish now (push). Paper only, closed positions only."""
    from . import site

    try:
        out(site.status() if args.action == "status" else site.push())
    except ValueError as e:
        sys.exit(f"refused: {e}")


def main() -> None:
    """The `fp` command line: parse the arguments and run the subcommand."""
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("research")
    r.add_argument("symbols", nargs="+")

    nw = sub.add_parser("news", help="recent SEC filings and headlines for a ticker, or one document as text")
    nw.add_argument("symbol", nargs="?", default="")
    nw.add_argument("--hours", type=float, default=36, help="how far back to look")
    nw.add_argument("--text", metavar="URL", help="fetch this filing or article as plain text instead")

    rd = sub.add_parser("read", help="catalyst reads: add (a JSON form from --file or stdin), show, list")
    rd.add_argument("action", choices=["add", "show", "list"])
    rd.add_argument("symbol", nargs="?", default="")
    rd.add_argument("--file", help="add: the form as a JSON file (default: stdin)")
    rd.add_argument("--date", help="YYYY-MM-DD (default today)")
    rd.add_argument("--replace", action="store_true", help="add: overwrite today's read (new information came out)")

    gt = sub.add_parser("gate", help="run today's read for a ticker through a strategy's entry rules")
    gt.add_argument("symbol")
    gt.add_argument("--strategy", default="inplay-long")
    gt.add_argument("--date", help="the read's date YYYY-MM-DD (default today)")

    ob = sub.add_parser("orb", help="the opening-range breakout order: entry stop-limit, stop, target and size")
    ob.add_argument("symbol")
    ob.add_argument("--high", type=float, required=True, help="the opening range's high")
    ob.add_argument("--low", type=float, required=True, help="the opening range's low")
    ob.add_argument("--account", type=float, help="account value: also size the order")
    ob.add_argument("--pct", type=float, help="override the risk %% (default 5)")

    ov = sub.add_parser("overnight", help="for the read: did the gap form by 4 AM ET or pre-market, overnight volume")
    ov.add_argument("symbol")
    ov.add_argument("--price", type=float, required=True, help="the scan's price")
    ov.add_argument("--gap-pct", type=float, required=True, help="the scan's gap from the official 4 PM close, %%")
    ov.add_argument("--date", help="the read's date YYYY-MM-DD (default today)")

    cb = sub.add_parser("calibrate", help="reads and their trades' P/L by score, gap fit, catalyst, overnight data")
    cb.add_argument("--since", help="first read date YYYY-MM-DD")

    fd = sub.add_parser("fades", help="simulate a same-day short on each read's day (measurement only), or --summary")
    when = fd.add_mutually_exclusive_group()
    when.add_argument("--date", help="one day's reads, YYYY-MM-DD (default: today)")
    when.add_argument("--since", help="every read from YYYY-MM-DD through today")
    fd.add_argument("--summary", action="store_true", help="aggregate private/logs/fades.jsonl instead of simulating")

    vw = sub.add_parser("vwap", help="for passing reads with no 9:30 breakout, simulate an entry back above VWAP "
                                     "(measurement only), or --summary")
    when = vw.add_mutually_exclusive_group()
    when.add_argument("--date", help="one day's reads, YYYY-MM-DD (default: today)")
    when.add_argument("--since", help="every read from YYYY-MM-DD through today")
    vw.add_argument("--summary", action="store_true", help="the running count and R from private/logs/vwap.jsonl")

    sh = sub.add_parser("shadow", help="five simulated buys at the open a day: the day's top reads, whatever the gate "
                                       "said (measurement only), or --summary")
    when = sh.add_mutually_exclusive_group()
    when.add_argument("--date", help="one day's reads, YYYY-MM-DD (default: today)")
    when.add_argument("--since", help="every read from YYYY-MM-DD through today")
    sh.add_argument("--summary", action="store_true", help="the running record from private/logs/shadow.jsonl")

    oc = sub.add_parser("outcomes", help="what every read's stock did over the next five sessions, traded or not "
                                         "(measurement only), or --summary: did the reads predict it?")
    oc.add_argument("--since", help="reads from YYYY-MM-DD on (default: all)")
    oc.add_argument("--summary", action="store_true", help="the comparison, from private/logs/outcomes.jsonl")

    bk = sub.add_parser("books", help="four strategies side by side on simulated money, against SPY (no orders): drop, "
                                      "gamma, run, summary")
    bk.add_argument("action", choices=["drop", "gamma", "run", "summary"])
    bk.add_argument("symbol", nargs="?", help="drop: the stock that fell")
    bk.add_argument("--move", type=float, help="drop: its one-day move in %%, e.g. -12.4")
    bk.add_argument("--news", choices=["none", "found"], help="drop: does any news explain it?")
    bk.add_argument("--why", help="drop: what was found, or where you looked, in one line")
    bk.add_argument("--source", action="append", help="drop: a link or filing id behind the news (repeat)")
    bk.add_argument("--date", help="run: log through this day, YYYY-MM-DD (default: today)")

    rp = sub.add_parser("replay", help="steady and bounce on past prices (no orders, run by hand): fetch (a few hours, once; "
                                       "starts again where it stopped), steady, bounce")
    rp.add_argument("action", choices=["fetch", "steady", "bounce"])
    rp.add_argument("--final", action="store_true", help="open the years kept aside: once, after a judged result")
    rp.add_argument("--listing", help="fetch: a CSV with a `symbol` column of delisted tickers Alpaca may be missing")
    rp.add_argument("--data", help="where the download and the results are kept (default: replay-data/)")

    sc = sub.add_parser("scan", help="merge a scan's pages, say when it's short (200 rows a page) and where the next "
                                     "page starts, and screen the names: kept, needing a market cap, skipped by reason")
    sc.add_argument("--file", action="append", required=True,
                    help="a saved preview_scan answer, one per page, in the order they were run (repeat)")
    sc.add_argument("--min-cap-b", type=float, default=0.3,
                    help="market-cap floor in $ billions (default 0.3; 10 for the large-cap scan)")
    sc.add_argument("--caps", action="append",
                    help="get_equity_fundamentals answers for the blank caps (repeat): fills them in")
    sc.add_argument("--not-in", action="append",
                    help="another scan's saved answers (repeat): its names are skipped as in_first_scan")
    sc.add_argument("--stale", help="SYM,SYM: gaps the live-quote check didn't confirm (skipped as stale_gap)")
    sc.add_argument("--after-hours", action="store_true",
                    help="the evening scan: the gap is its 'AH chg' column (tradeAllDay.price / price - 1, the move "
                         "since today's close), not '%% Change' (the whole day's move)")

    rk = sub.add_parser("rank", help="rank the pre-market gappers by this morning's volume against a normal day")
    rk.add_argument("--file", help="JSON rows {symbol, gap_pct, volume, market_date, average_volume_30_days, "
                                   "average_volume}, or a raw get_equity_fundamentals answer (default: stdin)")
    rk.add_argument("--top", type=int, default=15, help="how many to read (default 15)")
    rk.add_argument("--date", help="the scan's day, YYYY-MM-DD (default: today)")

    op = sub.add_parser("opt", help="the option for a pick that passed the gate (options only): call, debit spread "
                                    "or none, from the read's expected move vs the move the option price implies")
    op.add_argument("action", choices=["pick", "summary"])
    op.add_argument("symbol", nargs="?")
    op.add_argument("--chain", help="pick: JSON of the expiry's calls {expiration, calls: [{strike, bid, ask, iv, "
                                    "delta, theta}], put: {strike, bid, ask}} from Robinhood's option quotes")
    op.add_argument("--spot", type=float, help="pick: the stock's price now (its ask at the breakout)")
    op.add_argument("--stop", type=float, help="pick: the stock's stop (the opening range low, from fp orb)")
    op.add_argument("--account", type=float, help="pick: the account value (paper: fp paper status)")
    op.add_argument("--date", help="pick: the read's date, YYYY-MM-DD (default: today)")
    op.add_argument("--no-log", action="store_true", help="pick: don't log to private/logs/options.jsonl")
    op.add_argument("--since", help="summary: picks from YYYY-MM-DD on")

    wp = sub.add_parser("winprob", help="the win-chance log (paper only): add a forecast before the open, or a "
                                        "summary with the Brier score (logging only)")
    wp.add_argument("action", choices=["add", "summary"])
    wp.add_argument("symbol", nargs="?")
    wp.add_argument("--p", type=float, help="the chance the trade wins if its entry fills, 0 to 1")
    wp.add_argument("--why", help="a one-line reason")
    wp.add_argument("--date", help="the read's date, YYYY-MM-DD (default: today)")
    wp.add_argument("--since", help="summary: forecasts from YYYY-MM-DD on")

    from . import quant
    qt = sub.add_parser("quant", help="the five quant checks (luck, tries, edge, size, sealed test) on each setup's "
                                      "closed paper trades; read-only")
    qt.add_argument("--since", help="closed trades from YYYY-MM-DD on (default: the paper account's start)")
    qt.add_argument("--cost-pct", type=float, default=quant.COST_PCT,
                    help="assumed round-trip cost, %% of the premium (fees and slippage past the paper fill)")
    qt.add_argument("--before", action="append", metavar="SETUP=VALUE",
                    help="the setup's earlier test or replay result (only its sign is used); repeat per setup")
    qt.add_argument("--extra-tries", type=int, default=0, help="ideas tested that no log holds (replays, by hand)")
    qt.add_argument("--runs", type=int, default=quant.RUNS, help="simulated traders and sizing runs")
    qt.add_argument("--json", action="store_true", help="the full numbers as JSON instead of the tables")
    qt.add_argument("--by-trend", action="store_true",
                    help="also break closed trades down by the ADX and ATR %% logged on their reads (no check)")

    gy = sub.add_parser("graveyard", help="rejected and retired setups, each with the rule that did it and why, so a "
                                          "dead idea isn't retested; the setup drawdown stop (paper)")
    gy.add_argument("action", choices=["add", "check", "list", "setups", "revive"],
                    help="add: bury a setup or idea; check: is it buried, and its history; list: every setup; "
                         "setups: each paper setup's drawdown against its limit; revive: the owner brings one back")
    gy.add_argument("setup", nargs="?", default="", help="the setup's thesis tag (inplay), or a short idea name")
    gy.add_argument("--kind", choices=["rejected", "retired"], default="rejected",
                    help="add: rejected (tested or proposed, turned down) or retired (traded, then stopped)")
    gy.add_argument("--rule", help="add: the gate, test or review that rejected it (e.g. 'weekly review 2026-12-18')")
    gy.add_argument("--reason", help="add: why, in a line; revive: what changed since")
    gy.add_argument("--evidence", help="add: the numbers behind it (trades, win rate, R, the sample's dates)")

    ah = sub.add_parser("ah", help="the after-hours entry test (paper only, simulated from bars, no orders)")
    ah.add_argument("action", choices=["add", "run", "summary"],
                    help="add: log an evening read as a candidate; run: simulate and log finished entries; "
                         "summary: compare them with the 9:30 trades on the same reads")
    ah.add_argument("symbol", nargs="?", default="")
    ah.add_argument("--date", help="add: the read's date, the next trading day (default: the next weekday)")
    ah.add_argument("--news-at", help="add: when the news came out, ET, YYYY-MM-DDTHH:MM (EDGAR's acceptance time "
                                      "or the headline's)")
    ah.add_argument("--account", type=float, help="add: the account value to size from (default: the paper account)")
    ah.add_argument("--since", help="summary: candidates whose read day is on or after YYYY-MM-DD")

    c = sub.add_parser("check")
    c.add_argument("tool", choices=sorted(["place_equity_order", "place_option_order"]))
    c.add_argument("order_json", help="the tool's arguments as JSON, exactly as you'd send them")

    pf = sub.add_parser("preflight", help="pre-trade checklist: every mechanical entry rule, before plan add")
    pf.add_argument("symbol")
    pf.add_argument("--price", type=float, required=True, help="the entry: the breakout's trigger price")
    pf.add_argument("--stop", type=float, required=True)
    pf.add_argument("--target", type=float, required=True)
    pf.add_argument("--source", required=True, help="the read behind it: read:YYYY-MM-DD/SYMBOL")
    pf.add_argument("--strategy", default="inplay-long")
    pf.add_argument("--new-setup", action="store_true", help="re-entry after a losing exit on a new catalyst")

    lk = sub.add_parser("lock", help="one machine at a time: acquire before orders, release at the end")
    lk.add_argument("action", choices=["acquire", "refresh", "release", "status"])

    pk = sub.add_parser("peak", help="drawdown baseline: show it, or reset it (owner only, after a review)")
    pk.add_argument("action", choices=["show", "reset"])

    sz = sub.add_parser("size", help="contracts or shares so a full loss is a fixed %% of the account")
    sz.add_argument("--account", type=float, required=True, help="account value from get_portfolio")
    sz.add_argument("--option-cost", type=float, help="max loss per contract in dollars (premium x 100)")
    sz.add_argument("--entry", type=float, help="shares: entry price")
    sz.add_argument("--stop", type=float, help="shares: stop price")
    sz.add_argument("--pct", type=float, help="override the risk %% (default 5)")

    sub.add_parser("blocks")

    pl = sub.add_parser("plan", help="exit plans: add before entry, raise-stop as it works, close after exit, list")
    pl.add_argument("action", choices=["add", "raise-stop", "close", "list"])
    pl.add_argument("symbol", nargs="?", default="")
    pl.add_argument("--asset", choices=["stock", "option"], default="stock")
    pl.add_argument("--direction", choices=["bullish", "bearish"], default="bullish",
                    help="direction of the UNDERLYING move you need (puts are bearish)")
    pl.add_argument("--stop", type=float, help="underlying price where the thesis is wrong")
    pl.add_argument("--target", type=float, help="underlying price to take profit")
    pl.add_argument("--expiration", help="option expiry YYYY-MM-DD")
    pl.add_argument("--premium-stop", type=float, help="option premium for the resting stop order")
    pl.add_argument("--price", type=float, help="underlying's current price; reward:risk is checked from it")
    pl.add_argument("--existing", action="store_true",
                    help="rebuild the plan for a position already held (skips the reward:risk check)")
    pl.add_argument("--thesis", default="")
    pl.add_argument("--reason", default="", help="why the position was closed (for close)")

    ex = sub.add_parser("exits", help="check open plans against current prices")
    ex.add_argument("--price", action="append", default=[], help="SYMBOL=PX override, e.g. from Robinhood quotes")

    mn = sub.add_parser("monitor", help="the watcher: poll quotes, exit with one JSON line per event or at the heartbeat")
    mn.add_argument("--minutes", type=float, default=30, help="heartbeat: exit after this long with no event")
    mn.add_argument("--interval", type=float, default=60, help="seconds between polls")
    mn.add_argument("--close", default="16:00", help="ET close, HH:MM (13:00 on early-close days)")
    mn.add_argument("--stats", action="store_true", help="per-day runs, events and wake-ups vs a 15-minute loop")
    mn.add_argument("--since", help="--stats: first day YYYY-MM-DD")

    w = sub.add_parser("wash", help="log a loss exit's 30-day wash-sale window (logging only), or list them")
    w.add_argument("action", choices=["add", "list"])
    w.add_argument("symbol", nargs="?", default="", help="the underlying, e.g. XYZ for an XYZ put")
    w.add_argument("--loss", type=float, help="realized loss in dollars, as a positive number")
    w.add_argument("--date", help="sale date YYYY-MM-DD (default today)")
    w.add_argument("--asset", choices=["stock", "option"], default="stock")
    w.add_argument("--contract", default="", help="for options, e.g. 'XYZ 2026-11-20 100P' or '100/95P'")
    w.add_argument("--note", default="")
    w.add_argument("--all", action="store_true", help="list: include windows that have ended")

    j = sub.add_parser("journal")
    j.add_argument("symbol")
    j.add_argument("action", choices=["trade", "skip", "exit"])
    j.add_argument("--thesis", required=True)
    j.add_argument("--confidence", type=float, required=True, help="0-1")
    j.add_argument("--source", default="", help="the read behind it: read:YYYY-MM-DD/SYMBOL (trade and skip)")
    j.add_argument("--type", choices=["shares", "call", "put", "spread"],
                   help="trade (required): what was bought, for the track record's by-type split")
    j.add_argument("--pnl", type=float, help="exit: realized P/L in dollars (negative for a loss)")
    j.add_argument("--pnl-pct", type=float, help="exit: realized P/L as a %% of the position's cost")

    rec = sub.add_parser("record", help="track record: live realized P/L")
    rec.add_argument("--readme", action="store_true", help="rewrite the track-record block in private/README.md")
    rec.add_argument("--account-value", type=float, help="current account value (from get_portfolio)")

    it = sub.add_parser("init", help="set up private/ (your limits, notes, journal, plans); safe to re-run")
    it.add_argument("--github", nargs="?", const="fine-print-private", default="", metavar="NAME",
                    help="also create a private GitHub repo (default: <your gh login>/fine-print-private) and push to it")
    it.add_argument("--clone", nargs="?", const="auto", default="", metavar="URL",
                    help="another machine: clone your private repo (default: <your gh login>/fine-print-private)")
    it.add_argument("--check", action="store_true", help="only report what's set up and what's missing")
    it.add_argument("--fresh", action="store_true",
                    help="once per machine: move private/ from rh-gex-trader to fine-print (old files out, new paper)")
    it.add_argument("--cash", type=float, help="with --fresh: start the paper account with this much")

    sy = sub.add_parser("sync", help="commit private/, then pull and push it when it has a remote")
    sy.add_argument("-m", "--message", default="cycle: notes, journal, plans", help="commit message")
    sy.add_argument("--pull", action="store_true", help="only pull (start of an exit check)")

    st = sub.add_parser("site", help="closed paper trades to a website's ingest API: status, push (needs INGEST_TOKEN)")
    st.add_argument("action", choices=["status", "push"])

    pp = sub.add_parser("paper", help="paper trading: start, order, cancel, check (fills resting orders), status, "
                                       "costs (P/L at the ask and bid)")
    pp.add_argument("action", choices=["start", "order", "cancel", "check", "status", "costs"])
    pp.add_argument("key", nargs="?", help="symbol, contract ('NVDA 2026-11-20 200C') or, for cancel, an order id")
    pp.add_argument("--cash", type=float, help="start: the paper account's starting cash")
    pp.add_argument("--restart", action="store_true",
                    help="start (owner only): end the current paper run and start again with --cash")
    pp.add_argument("--side", choices=["buy", "sell"])
    pp.add_argument("--qty", type=float)
    pp.add_argument("--type", choices=["market", "limit", "stop_market", "stop_limit"], default="limit")
    pp.add_argument("--limit", type=float)
    pp.add_argument("--stop", type=float)
    pp.add_argument("--quote", action="append", default=[], metavar="KEY=BID,ASK",
                    help="live Robinhood quote; repeat per symbol or contract")
    pp.add_argument("--no-bars", action="store_true",
                    help="check: don't read Yahoo 1-minute lows/highs for stops (lows for sell stops, highs for buy stops)")

    h = sub.add_parser("hook")
    h.add_argument("stage", choices=["pre", "post"])

    args = p.parse_args()
    if args.cmd == "hook":
        from . import hook
        return hook.main(args.stage)
    if args.cmd == "paper" and args.action == "start" and args.cash is None:
        p.error("paper start needs --cash")
    if args.cmd == "paper" and args.restart and args.action != "start":
        p.error("--restart only works with paper start")
    if args.cmd == "init" and args.fresh and (args.clone or args.github or args.check):
        p.error("init --fresh runs on its own: set up or clone private/ first (fp init --clone), then --fresh")
    if args.cmd == "init" and args.cash is not None and not args.fresh:
        p.error("init --cash only works with --fresh (to start a paper account otherwise: fp paper start --cash N)")
    if args.cmd == "paper" and args.action in ("order", "cancel") and not args.key:
        p.error("paper order/cancel needs a symbol, contract or order id")
    if args.cmd == "paper" and args.action == "order" and (args.side is None or args.qty is None):
        p.error("paper order needs --side and --qty")
    if args.cmd == "plan" and args.action != "list" and not args.symbol:
        p.error("plan add/close needs a symbol")
    if args.cmd == "plan" and args.action == "add" and (args.stop is None or args.target is None):
        p.error("plan add needs --stop and --target")
    if args.cmd == "ah" and args.action == "add" and (not args.symbol or not args.news_at):
        p.error("ah add needs a symbol and --news-at")
    if args.cmd == "opt" and args.action == "pick" and (not args.symbol or None in (args.chain, args.spot, args.stop,
                                                                                    args.account)):
        p.error("opt pick needs a symbol, --chain, --spot, --stop and --account")
    if args.cmd == "books" and args.action == "drop" and (not args.symbol or args.move is None or not args.news
                                                          or not args.why):
        p.error("books drop needs a symbol, --move, --news and --why")
    if args.cmd == "winprob" and args.action == "add" and (not args.symbol or args.p is None or not args.why):
        p.error("winprob add needs a symbol, --p and --why")
    if args.cmd == "graveyard" and args.action in ("add", "check", "revive") and not args.setup:
        p.error(f"graveyard {args.action} needs a setup name")
    if args.cmd == "graveyard" and args.action == "add" and not (args.rule and args.reason):
        p.error("graveyard add needs --rule and --reason")
    if args.cmd == "graveyard" and args.action == "revive" and not args.reason:
        p.error("graveyard revive needs --reason")
    if args.cmd == "read" and args.action == "show" and not args.symbol:
        p.error("read show needs a symbol")
    if args.cmd == "wash" and args.action == "add" and (not args.symbol or args.loss is None):
        p.error("wash add needs a symbol and --loss")
    {"research": cmd_research, "news": cmd_news, "read": cmd_read, "gate": cmd_gate, "orb": cmd_orb,
     "calibrate": cmd_calibrate, "overnight": cmd_overnight, "fades": cmd_fades, "vwap": cmd_vwap, "shadow": cmd_shadow, "books": cmd_books, "replay": cmd_replay, "outcomes": cmd_outcomes, "ah": cmd_ah,
     "winprob": cmd_winprob, "graveyard": cmd_graveyard, "quant": cmd_quant, "opt": cmd_opt, "rank": cmd_rank, "scan": cmd_scan, "check": cmd_check, "blocks": cmd_blocks, "plan": cmd_plan, "exits": cmd_exits, "wash": cmd_wash,
     "journal": cmd_journal, "monitor": cmd_monitor, "record": cmd_record,
     "size": cmd_size, "lock": cmd_lock, "peak": cmd_peak, "preflight": cmd_preflight, "init": cmd_init,
     "sync": cmd_sync, "site": cmd_site, "paper": cmd_paper}[args.cmd](args)
