"""fine-print: the tools a Claude Code session uses to paper trade good news: buy it, hold it 20 sessions.

Agents read and judge; code checks, places and measures.

  drift     the strategy: feed|find|facts|decide|buy|review|reviewed|sell|exits|day|summary (paper only)
  news      recent SEC filings and news headlines for a ticker, or one document as text (--text URL)
  read      save a catalyst read (the form), show one, or list a day's
  scan      merge a scan's pages (200 rows each), say when it's short, and why each dropped name was skipped
  rank      rank the movers by today's volume against a normal day
  graveyard rejected and retired setups with the rule and reason, the setup drawdown stop's status, revive (owner)
  quant     the five quant checks on each setup's paper record: luck, tries, edge, size, sealed test (read-only)
  blocks    blocked symbols, logged wash-sale windows, limits and today's orders
  wash      log a loss exit and its 30-day wash-sale window (logging only), or list them
  record    track record: realized P/L, win rate by confidence and tag (--readme updates private/README.md)
  lock      one machine at a time: acquire|release|status the session lock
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
from datetime import date
from pathlib import Path

from . import paths


def out(obj) -> None:
    """Print a result as indented JSON."""
    print(json.dumps(obj, indent=2, default=str))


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
            out(reads.save(form, day, replace=args.replace))
        elif args.action == "show":
            day = args.date or date.today().isoformat()
            out(reads.load(f"{day}/{args.symbol.upper()}"))
        else:
            day = args.date or date.today().isoformat()
            out([{k: r[k] for k in ("id", "catalyst_type", "materiality", "gap_fits_news")}
                 for r in reads.all_reads(since=day) if r["id"].startswith(day)])
    except (ValueError, json.JSONDecodeError) as e:
        sys.exit(f"refused: {e}")


def _form(args) -> dict | list:
    """An agent's answer: JSON from --file, or stdin."""
    return json.loads(Path(args.file).read_text(encoding="utf-8") if args.file else sys.stdin.read())


def cmd_drift(args) -> None:
    """`fp drift`: the strategy's steps, in the order the playbook runs them. Paper only."""
    from . import drift, guardrails, init, lock, news, outcomes, paper

    now, sym = guardrails.now_et(), args.what[0] if args.what else ""
    try:
        quotes = paper.parse_quotes(args.quote)
        if args.action in ("buy", "reviewed", "sell", "exits", "day"):
            _writes_paper(init, lock)
        if args.action in ("buy", "sell") and sym.upper() not in quotes:
            raise ValueError(f"{args.action} needs a symbol and its live quote: --quote {sym.upper() or 'SYM'}=BID,ASK")
        if args.action == "feed":
            news.load_env()
            out(news.feed(args.hours))
        elif args.action == "find":
            blocked = guardrails.active_blocks(guardrails.load(), now.date())
            form = _form(args)
            for r in form.get("candidates") or []:
                if str(r.get("symbol", "")).upper() in blocked:
                    raise ValueError(f"{r['symbol']} is blocked: {blocked[r['symbol'].upper()]}")
            out(drift.find(form, now))
        elif args.action == "facts":
            out([drift.same_facts(rid, now) for rid in args.what] if args.what else {"waiting": drift.decidable(now)})
        elif args.action == "decide":
            form = _form(args)
            agent = drift.AGENTS[args.second]
            out([{k: d[k] for k in ("symbol", "verdict", "p_beats_spy")}
                 for d in [drift.decide(f, now, agent=agent) for f in (form if isinstance(form, list) else [form])]])
        elif args.action == "settle":
            out([{k: d.get(k) for k in ("date", "symbol", "verdict", "p_beats_spy", "why", "agent", "models",
                                          "instead")}
                 for d in drift.settle(now)])
        elif args.action == "buy":
            out(drift.buy(sym, quotes[sym.upper()], now))
        elif args.action == "review":
            out(drift.review_facts(now))
        elif args.action == "reviewed":
            out(drift.review(_form(args), now))
        elif args.action == "sell":
            out(drift.sell(sym, quotes[sym.upper()], now))
        elif args.action == "exits":
            out(drift.run_exits(quotes, now))
        elif args.action == "day":
            out({**drift.log_day(now), "followed": outcomes.run(now), "trades": outcomes.trades(now)})
        else:
            out(outcomes.summary())
    except (ValueError, FileNotFoundError) as e:
        sys.exit(f"refused: {e}")


def _writes_paper(init, lock) -> None:
    """Before changing the paper account: it syncs through git, so pull first and let only the machine running the day
    write it, or two copies conflict."""
    if init.remote(paths.PRIVATE):
        try:
            init.sync("", pull_only=True)
        except ValueError as e:
            # Two writers (a conflict, or local changes the pull would overwrite) must stop for the user; a network or
            # GitHub hiccup must never stop paper stops and exits.
            if init.two_writers(str(e)):
                sys.exit(f"refused: {e}")
            print(f"warning: couldn't pull private/ first ({e}); going on with this machine's copy", file=sys.stderr)
    if why := lock.held_elsewhere():
        sys.exit(f"refused: {why}; the paper account is written only by the machine that holds it "
                 "(`fp paper status` still reads it)")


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


def cmd_scan(args) -> None:
    """`fp scan`: merge a scan's pages and report what's kept, what's missing and why names were skipped."""
    from . import guardrails, scan, scanrank

    def load(f):
        data = json.loads(Path(f).read_text(encoding="utf-8"))
        return data if isinstance(data, list) else [data]

    try:
        pages = [scan.page(a) for f in args.file for a in load(f)]
        exclude = {r["symbol"] for f in args.not_in or [] for a in load(f) for r in scan.page(a)["rows"]}
        caps = {}
        for f in args.caps or []:
            caps.update(scan.caps_from(scanrank.rows_from(json.loads(Path(f).read_text(encoding="utf-8")))))
        active = guardrails.active_blocks(guardrails.load(), date.today())
    except (ValueError, OSError) as e:
        sys.exit(f"refused: {e}")
    syms = [r["symbol"] for p in pages for r in p["rows"]]
    out(scan.run(pages, min_cap_b=args.min_cap_b, blocked=scan.blocked_symbols(active, syms), caps=caps,
                 exclude=exclude))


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


def cmd_quant(args) -> None:
    """`fp quant`: the five quant checks on each setup's closed paper trades. Reads only; writes nothing."""
    from . import dailyloss, graveyard, guardrails, paper, quant, record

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
    rep = quant.report(record.load(), graveyard.load(), st["starting_cash"], max_dd,
                       since=args.since or st["started"][:10], cost_pct=args.cost_pct, before=before,
                       extra_tries=args.extra_tries, runs=args.runs)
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


def cmd_lock(args) -> None:
    """`fp lock`: acquire, release or show the one-machine session lock."""
    from . import lock

    if args.action == "acquire":
        try:
            out(lock.acquire())
        except ValueError as e:
            sys.exit(f"refused: {e}")
    elif args.action == "release":
        out(lock.release())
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


def cmd_blocks(args) -> None:
    """`fp blocks`: blocked symbols, wash-sale windows, the limits and today's orders."""
    from . import guardrails, hook, washlog

    cfg = guardrails.load()
    accounts = json.loads(hook.ACCOUNT.read_text()) if hook.ACCOUNT.exists() else {}
    dollars = {}
    for acct in accounts:
        try:
            dollars[acct] = {n: guardrails.limit(cfg["limits"], n, hook.account_value(acct))
                             for n in ("order", "daily_deployed")}
        except ValueError as e:
            dollars[acct] = str(e)
    out({"active_blocks": guardrails.active_blocks(cfg, date.today()), "wash_sale_windows": washlog.active(),
         "limits": cfg["limits"],
         "account_values": accounts, "dollar_limits_today": dollars, "today_ledger": hook.ledger_today()})


def cmd_wash(args) -> None:
    """`fp wash`: log a loss exit's wash-sale window, or list them."""
    from . import washlog

    if args.action == "list":
        return out(washlog.load() if args.all else washlog.active())
    try:
        out(washlog.add(args.symbol, args.loss, args.date, args.note))
    except ValueError as e:
        sys.exit(f"refused: {e}")


def cmd_record(args) -> None:
    """`fp record`: the paper account's track record, optionally written into private/README.md."""
    from . import paper, record

    try:
        st = paper.summary(paper.load())
    except ValueError as e:
        sys.exit(f"refused: {e}")
    s = record.summarize([e for e in record.load() if e.get("paper")])
    if args.readme:
        record.write_readme(record.render(s, st, args.account_value))
    out({**s, "account": st})


def cmd_paper(args) -> None:
    """`fp paper`: start the paper account, show it, or show what its fills cost."""
    from . import init, lock, paper

    try:
        if args.action == "start":
            _writes_paper(init, lock)
            out(paper.start(args.cash, restart=args.restart))
        elif args.action == "costs":
            out(paper.costs(paper.load()))
        else:
            out(paper.summary(paper.load()))
    except ValueError as e:
        sys.exit(f"refused: {e}")


def cmd_init(args) -> None:
    """`fp init`: set up or check private/."""
    from . import init

    try:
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

    dr = sub.add_parser("drift", help="the strategy, step by step (paper only): feed, find, facts, decide, settle, buy, "
                                      "review, reviewed, sell, exits, day, summary")
    dr.add_argument("action", choices=["feed", "find", "facts", "decide", "settle", "buy", "review", "reviewed", "sell",
                                       "exits", "day", "summary"])
    dr.add_argument("what", nargs="*", help="facts: read ids (none: which are waiting); buy, sell: the symbol")
    dr.add_argument("--file", help="find, decide, reviewed: the agent's answer as JSON (default: stdin)")
    dr.add_argument("--second", action="store_true", help="decide: this is the second opinion's answer")
    dr.add_argument("--hours", type=float, default=18, help="feed: how far back to look")
    dr.add_argument("--quote", action="append", default=[], metavar="SYM=BID,ASK", help="live Robinhood quote (repeat)")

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

    rk = sub.add_parser("rank", help="rank the pre-market gappers by this morning's volume against a normal day")
    rk.add_argument("--file", help="JSON rows {symbol, gap_pct, volume, market_date, average_volume_30_days, "
                                   "average_volume}, or a raw get_equity_fundamentals answer (default: stdin)")
    rk.add_argument("--top", type=int, default=15, help="how many to read (default 15)")
    rk.add_argument("--date", help="the scan's day, YYYY-MM-DD (default: today)")

    from . import quant
    qt = sub.add_parser("quant", help="the five quant checks (luck, tries, edge, size, sealed test) on each setup's "
                                      "closed paper trades; read-only")
    qt.add_argument("--since", help="closed trades from YYYY-MM-DD on (default: the paper account's start)")
    qt.add_argument("--cost-pct", type=float, default=quant.COST_PCT,
                    help="assumed round-trip cost, %% of the position (slippage past the paper fill)")
    qt.add_argument("--before", action="append", metavar="SETUP=VALUE",
                    help="the setup's earlier test or replay result (only its sign is used); repeat per setup")
    qt.add_argument("--extra-tries", type=int, default=0, help="ideas tested that no log holds (replays, by hand)")
    qt.add_argument("--runs", type=int, default=quant.RUNS, help="simulated traders and sizing runs")
    qt.add_argument("--json", action="store_true", help="the full numbers as JSON instead of the tables")

    gy = sub.add_parser("graveyard", help="rejected and retired setups, each with the rule that did it and why, so a "
                                          "dead idea isn't retested; the setup drawdown stop (paper)")
    gy.add_argument("action", choices=["add", "check", "list", "setups", "revive"],
                    help="add: bury a setup or idea; check: is it buried, and its history; list: every setup; "
                         "setups: each paper setup's drawdown against its limit; revive: the owner brings one back")
    gy.add_argument("setup", nargs="?", default="", help="the setup's thesis tag (drift), or a short idea name")
    gy.add_argument("--kind", choices=["rejected", "retired"], default="rejected",
                    help="add: rejected (tested or proposed, turned down) or retired (traded, then stopped)")
    gy.add_argument("--rule", help="add: the test or review that rejected it (e.g. 'weekly review 2026-12-18')")
    gy.add_argument("--reason", help="add: why, in a line; revive: what changed since")
    gy.add_argument("--evidence", help="add: the numbers behind it (trades, win rate, R, the sample's dates)")

    lk = sub.add_parser("lock", help="one machine at a time: acquire before orders, release at the end")
    lk.add_argument("action", choices=["acquire", "release", "status"])

    pk = sub.add_parser("peak", help="drawdown baseline: show it, or reset it (owner only, after a review)")
    pk.add_argument("action", choices=["show", "reset"])

    sub.add_parser("blocks")

    w = sub.add_parser("wash", help="log a loss exit's 30-day wash-sale window (logging only), or list them")
    w.add_argument("action", choices=["add", "list"])
    w.add_argument("symbol", nargs="?", default="", help="the stock sold at a loss")
    w.add_argument("--loss", type=float, help="realized loss in dollars, as a positive number")
    w.add_argument("--date", help="sale date YYYY-MM-DD (default today)")
    w.add_argument("--note", default="")
    w.add_argument("--all", action="store_true", help="list: include windows that have ended")

    rec = sub.add_parser("record", help="the paper account's track record: realized P/L")
    rec.add_argument("--readme", action="store_true", help="rewrite the track-record block in private/README.md")
    rec.add_argument("--account-value", type=float, help="the account's value (default: as last marked)")

    it = sub.add_parser("init", help="set up private/ (your limits, notes, journal, plans); safe to re-run")
    it.add_argument("--github", nargs="?", const="fine-print-private", default="", metavar="NAME",
                    help="also create a private GitHub repo (default: <your gh login>/fine-print-private) and push to it")
    it.add_argument("--clone", nargs="?", const="auto", default="", metavar="URL",
                    help="another machine: clone your private repo (default: <your gh login>/fine-print-private)")
    it.add_argument("--check", action="store_true", help="only report what's set up and what's missing")

    sy = sub.add_parser("sync", help="commit private/, then pull and push it when it has a remote")
    sy.add_argument("-m", "--message", default="notes, journal, plans", help="commit message")
    sy.add_argument("--pull", action="store_true", help="only pull (start of an exit check)")

    st = sub.add_parser("site", help="closed paper trades to a website's ingest API: status, push (needs INGEST_TOKEN)")
    st.add_argument("action", choices=["status", "push"])

    pp = sub.add_parser("paper", help="the paper account: start, status, costs (what crossing the spread cost)")
    pp.add_argument("action", choices=["start", "status", "costs"])
    pp.add_argument("--cash", type=float, help="start: the paper account's starting cash")
    pp.add_argument("--restart", action="store_true",
                    help="start (owner only): end the current paper run and start again with --cash")

    h = sub.add_parser("hook")
    h.add_argument("stage", choices=["pre", "post", "ran"])

    args = p.parse_args()
    if args.cmd == "hook":
        from . import hook
        return hook.main(args.stage)
    if args.cmd == "paper" and args.action == "start" and args.cash is None:
        p.error("paper start needs --cash")
    if args.cmd == "paper" and args.restart and args.action != "start":
        p.error("--restart only works with paper start")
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
    {"drift": cmd_drift, "news": cmd_news, "read": cmd_read,
     "graveyard": cmd_graveyard, "quant": cmd_quant, "rank": cmd_rank, "scan": cmd_scan, "blocks": cmd_blocks,
     "wash": cmd_wash, "record": cmd_record,
     "lock": cmd_lock, "peak": cmd_peak, "init": cmd_init,
     "sync": cmd_sync, "site": cmd_site, "paper": cmd_paper}[args.cmd](args)
