"""fine-print: the tools a Claude Code session uses to paper trade good news: buy it, hold it 20 sessions.

Agents read and judge; code checks, places and measures.

The strategy's steps (paper only), in the order CLAUDE.md runs them:

  feed      the market's news by stock
  find      save the finder's picks
  facts     what's known about each read that waits for a decision
  decide    save the decider's answers, or the second opinion's (--second)
  settle    turn the answers into today's picks, and say when they're too few (--final: buy the best pass instead)
  buy       buy a pick
  review    what the reviewer gets
  reviewed  save its answer
  sell      sell what the review said to sell
  swap      do the swap the review asked for, both sides or neither
  exits     stops hit and what's due to be sold
  day       after the close: raise the stops, log the account, follow every read
  summary   is it working? each agent against what it turned down

The day:

  run       go through the morning, afternoon or record run and start its agents; a system timer calls it (check, --rehearse)

The rest:

  news      recent SEC filings and news headlines for a ticker, or one document as text (--text URL)
  read      save a catalyst read (the form), show one, or list a day's
  scan      merge a scan's pages (200 rows each), say when it's short, and why each dropped name was skipped
  rank      rank the movers by today's volume against a normal day
  graveyard rejected and retired setups with the rule and reason, the setup drawdown stop's status, revive (owner)
  exam      a fixed test for the agents on saved documents: add a read to it, or run it (before and after changing a prompt)
  quant     the five quant checks on each setup's paper record: luck, tries, edge, size, sealed test (read-only)
  mine      your own stocks, which the bot doesn't buy: the list and why, or save what was read about your trades
  blocks    blocked symbols, your own stocks, open wash-sale windows, limits and today's orders
  wash      the bot's losing sales and their 30-day windows: list them, or log one by hand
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
    from . import guardrails, news, reads

    news.load_env()
    today = guardrails.now_et().date()
    try:
        if args.action == "add":
            text = Path(args.file).read_text(encoding="utf-8") if args.file else sys.stdin.read()
            form = json.loads(text)
            if not isinstance(form, dict):
                sys.exit("refused: the read must be one JSON object (the form), not a list or a value")
            if args.symbol and str(form.get("ticker", "")).upper() != args.symbol.upper():
                sys.exit(f"refused: the form's ticker {form.get('ticker')!r} isn't {args.symbol.upper()}")
            day = date.fromisoformat(args.date) if args.date else today
            out(reads.save(form, day, replace=args.replace, check=news.check))
        elif args.action == "show":
            out(reads.load(f"{args.date}/{args.symbol.upper()}" if args.date else reads.latest(args.symbol)))
        else:
            day = args.date or today.isoformat()
            out([{k: r[k] for k in ("id", "catalyst_type", "materiality", "gap_fits_news")}
                 for r in reads.all_reads(since=day) if r["id"].startswith(day)])
    except (ValueError, json.JSONDecodeError) as e:
        sys.exit(f"refused: {e}")


def _form(args) -> dict | list:
    """An agent's answer: JSON from --file, or stdin."""
    return json.loads(Path(args.file).read_text(encoding="utf-8") if args.file else sys.stdin.read())


STEPS = ("feed", "find", "facts", "decide", "settle", "buy", "review", "reviewed", "sell", "swap", "exits", "day", "summary")


def cmd_strategy(args) -> None:
    """The strategy's steps, `fp feed` to `fp summary`. Paper only."""
    from . import guardrails, init, lock, mine, news, outcomes, paper, strategy

    now, sym = guardrails.now_et(), getattr(args, "symbol", "").upper()
    try:
        if args.cmd in ("buy", "reviewed", "sell", "swap", "exits", "day"):
            _writes_paper(init, lock)
        quotes = paper.quotes(guardrails.now_et(), typed=getattr(args, "quote", ()))  # the ones the hook recorded
        if args.cmd == "feed":
            news.load_env()
            out(strategy.narrow(news.feed(args.hours), now, guardrails.active_blocks(guardrails.load(), now.date()), news.prices))
        elif args.cmd == "find":
            blocked = guardrails.active_blocks(guardrails.load(), now.date())
            if args.seen:
                return out(strategy.seen(now))
            form = _form(args)
            for r in form.get("candidates") or []:
                if str(r.get("symbol", "")).upper() in blocked:
                    raise ValueError(f"{r['symbol']} is blocked: {blocked[r['symbol'].upper()]}")
            out(strategy.find(form, now, wider=args.wider))
        elif args.cmd == "facts":
            out([strategy.same_facts(rid, now) for rid in args.read] if args.read else
                {"waiting": strategy.decidable(now), "wanted": strategy.READS_WANTED})
        elif args.cmd == "decide":
            form = _form(args)
            agent = strategy.AGENTS[args.second]
            out([{k: d[k] for k in ("symbol", "verdict", "p_beats_spy")}
                 for d in strategy.decide_all(form if isinstance(form, list) else [form], now, agent=agent)])
        elif args.cmd == "settle":
            rows, final = strategy.settle(now), strategy.best_left(now) if args.final else {}
            if final.get("weak_pick"):
                rows = strategy.settle(now)
            out({"decisions": [{k: d.get(k) for k in ("date", "symbol", "verdict", "p_beats_spy", "why", "agent", "models",
                                                      "instead", "weak", "cant_buy") if k in d or k not in ("weak", "cant_buy")}
                               for d in rows],
                 **(final if args.final else {"more_research": strategy.more_research(now)})})
        elif args.cmd == "buy":
            out(strategy.buy(sym, quotes.get(sym), now))
        elif args.cmd == "review":
            out(strategy.review_facts(now))
        elif args.cmd == "reviewed":
            out(strategy.review(_form(args), now))
        elif args.cmd == "sell":
            out(strategy.sell(sym, quotes.get(sym), now, price=args.price))
        elif args.cmd == "swap":
            out(strategy.swap(quotes, now))
        elif args.cmd == "exits":
            out(strategy.run_exits(quotes if args.sell or args.quote else {}, now))
        elif args.cmd == "day":
            out({**strategy.log_day(now), "followed": outcomes.run(now), "trades": outcomes.trades(now),
                 "your_stocks": mine.state(now.date())["warnings"]})
        else:
            out(outcomes.summary(every=args.all))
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
            print(news.page(news.document(args.text), args.start))
        except Exception as e:
            sys.exit(f"failed: {type(e).__name__}: {e}")
        return
    if not args.symbol:
        sys.exit("refused: pass a symbol, or --text URL")
    out(news.gather(args.symbol, args.hours))


def cmd_scan(args) -> None:
    """`fp scan`: merge a scan's pages and report what's kept, what's missing and why names were skipped."""
    from . import guardrails, mine, scan, scanrank

    def load(f):
        data = json.loads(Path(f).read_text(encoding="utf-8"))
        return data if isinstance(data, list) else [data]

    try:
        pages = [scan.page(a) for f in args.file for a in load(f)]
        exclude = {r["symbol"] for f in args.not_in or [] for a in load(f) for r in scan.page(a)["rows"]}
        caps = {}
        for f in args.caps or []:
            caps.update(scan.caps_from(scanrank.rows_from(json.loads(Path(f).read_text(encoding="utf-8")))))
        today = guardrails.now_et().date()
        active = guardrails.active_blocks(guardrails.load(), today)
    except (ValueError, OSError) as e:
        sys.exit(f"refused: {e}")
    syms = [r["symbol"] for p in pages for r in p["rows"]]
    out(scan.run(pages, min_cap_b=args.min_cap_b, caps=caps,
                 blocked={**mine.among(syms, today), **scan.blocked_symbols(active, syms)},
                 exclude=exclude))


def cmd_rank(args) -> None:
    """`fp rank`: rank the movers by today's volume against a normal day."""
    from . import guardrails, scanrank

    try:
        text = Path(args.file).read_text(encoding="utf-8") if args.file else sys.stdin.read()
        rows = scanrank.rows_from(json.loads(text))
        day = date.fromisoformat(args.date) if args.date else guardrails.now_et().date()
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


def cmd_run(args) -> None:
    """`fp run`: do the run that's due (or the named one), start to end."""
    from . import news, run

    if not (args.updated or args.rehearse or args.name == "check"):
        run.update()  # starts over on the newest code, with --updated
    news.load_env()
    try:
        if args.name == "check":
            return out(run.check(run.Day()))
        if args.rehearse:
            return out([run.go(name, run.rehearsal(name)) for name in ([args.name] if args.name else run.RUNS)])
        got = run.go(args.name, run.Day())
    except run.Stop as e:
        sys.exit(f"stopped: {e}")
    if got.get("stopped") or got.get("failed"):
        sys.exit(f"finished with problems: {'; '.join(got['failed'])} {got.get('stopped', '')}".rstrip())


def cmd_exam(args) -> None:
    """`fp exam`: add a read to the fixed test, or run it."""
    from . import exam, news

    news.load_env()
    try:
        if args.action == "add" and not args.read:
            raise ValueError("which read? fp exam add YYYY-MM-DD/SYMBOL")
        out(exam.add(args.read) if args.action == "add" else exam.take())
    except (ValueError, OSError) as e:
        sys.exit(f"refused: {e}")


def cmd_blocks(args) -> None:
    """`fp blocks`: blocked symbols, the owner's own stocks, wash-sale windows, the limits and today's orders."""
    from . import guardrails, hook, mine, washlog

    cfg = guardrails.load()
    accounts = json.loads(hook.ACCOUNT.read_text()) if hook.ACCOUNT.exists() else {}
    dollars = {}
    for acct in accounts:
        try:
            dollars[acct] = {n: guardrails.limit(cfg["limits"], n, hook.account_value(acct))
                             for n in ("order", "daily_deployed")}
        except ValueError as e:
            dollars[acct] = str(e)
    today = guardrails.now_et().date()
    out({"active_blocks": guardrails.active_blocks(cfg, today), "your_stocks": mine.state(today),
         "wash_sale_windows": washlog.active(),
         "limits": cfg["limits"],
         "account_values": accounts, "dollar_limits_today": dollars, "today_ledger": hook.ledger_today()})


def cmd_mine(args) -> None:
    """`fp mine`: the owner's own stocks and why each is skipped, or save what was read about their trades."""
    from . import guardrails, mine

    now = guardrails.now_et()
    if args.action == "show":
        return out(mine.state(now.date()))
    try:
        got = mine.save(_form(args), now)
    except (ValueError, FileNotFoundError) as e:
        sys.exit(f"refused: {e}")
    out({**got, **mine.state(now.date())})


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

    answer = argparse.ArgumentParser(add_help=False)
    answer.add_argument("--file", help="the agent's answer as JSON (default: stdin)")
    live = argparse.ArgumentParser(add_help=False)
    live.add_argument("--quote", action="append", default=[], metavar="SYM=BID,ASK",
                      help="only counts on a day when the hook couldn't read any of Robinhood's quotes")
    fd = sub.add_parser("feed", help="the market's news by stock, and which sources failed")
    fd.add_argument("--hours", type=float, default=18, help="how far back to look")
    fi = sub.add_parser("find", parents=[answer], help="save the finder's picks and what it left out")
    fi.add_argument("--wider", action="store_true", help="these come from the wider search")
    fi.add_argument("--seen", action="store_true", help="instead: what was chosen lately and left out today")
    fa = sub.add_parser("facts", help="the facts for these reads, or which reads wait for a decision")
    fa.add_argument("read", nargs="*", help="read ids, YYYY-MM-DD/SYMBOL (none: which are waiting)")
    dc = sub.add_parser("decide", parents=[answer], help="save the decider's answers")
    dc.add_argument("--second", action="store_true", help="this is the second opinion's answer")
    se = sub.add_parser("settle", help="turn today's answers into decisions: the picks, best first, and whether they're enough")
    se.add_argument("--final", action="store_true", help="nothing bought and no pick left: take the best pass, marked weak")
    by = sub.add_parser("buy", parents=[live], help="buy a pick, with its exit plan and its stop")
    by.add_argument("symbol")
    sub.add_parser("review", help="what the reviewer gets: each holding, its reason and its news")
    sub.add_parser("reviewed", parents=[answer], help="save the reviewer's answer")
    sl = sub.add_parser("sell", parents=[live], help="sell what today's review said to sell")
    sl.add_argument("symbol")
    sl.add_argument("--price", type=float, help="only for a stock that stopped trading: the deal price, or 0.01")
    sub.add_parser("swap", parents=[live], help="do the swap today's review asked for, both sides or neither")
    ex = sub.add_parser("exits", parents=[live], help="splits, stops hit and what's due")
    ex.add_argument("--sell", action="store_true", help="also sell what's due and has a fresh quote")
    sub.add_parser("day", help="after the close: raise the stops, log the account, follow every read")
    sm = sub.add_parser("summary", help="is it working? each agent's choices against the ones it didn't make")
    sm.add_argument("--all", action="store_true", help="count the finds, reads and decisions made under earlier rules too")

    nw = sub.add_parser("news", help="recent SEC filings and headlines for a ticker, or one document as text")
    nw.add_argument("symbol", nargs="?", default="")
    nw.add_argument("--hours", type=float, default=36, help="how far back to look")
    nw.add_argument("--text", metavar="URL", help="fetch this filing or article as plain text instead")
    nw.add_argument("--from", type=int, default=0, dest="start", metavar="N", help="with --text: start at this character")

    rd = sub.add_parser("read", help="catalyst reads: add (a JSON form from --file or stdin), show, list")
    rd.add_argument("action", choices=["add", "show", "list"])
    rd.add_argument("symbol", nargs="?", default="")
    rd.add_argument("--file", help="add: the form as a JSON file (default: stdin)")
    rd.add_argument("--date", help="YYYY-MM-DD (default: today; show: the stock's newest read)")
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

    rk = sub.add_parser("rank", help="rank the movers by today's volume against a normal day")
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
    gy.add_argument("setup", nargs="?", default="", help="the setup's thesis tag (fine-print), or a short idea name")
    gy.add_argument("--kind", choices=["rejected", "retired"], default="rejected",
                    help="add: rejected (tested or proposed, turned down) or retired (traded, then stopped)")
    gy.add_argument("--rule", help="add: the test or review that rejected it (e.g. 'weekly review 2026-12-18')")
    gy.add_argument("--reason", help="add: why, in a line; revive: what changed since")
    gy.add_argument("--evidence", help="add: the numbers behind it (trades, win rate, R, the sample's dates)")

    lk = sub.add_parser("lock", help="one machine at a time: acquire before orders, release at the end")
    lk.add_argument("action", choices=["acquire", "release", "status"])

    pk = sub.add_parser("peak", help="drawdown baseline: show it, or reset it (owner only, after a review)")
    pk.add_argument("action", choices=["show", "reset"])

    ru = sub.add_parser("run", help="do the run that's due, start to end (a system timer calls this)")
    ru.add_argument("name", nargs="?", choices=["morning", "afternoon", "record", "check"],
                    help="which one (default: the one that's due); check: can this machine do it?")
    ru.add_argument("--rehearse", action="store_true", help="print the steps, do none of them")
    ru.add_argument("--updated", action="store_true", help=argparse.SUPPRESS)

    ex = sub.add_parser("exam", help="a fixed test for the agents on saved documents")
    ex.add_argument("action", choices=["add", "run"], help="add: freeze a read as a case; run: test the reader and the decider")
    ex.add_argument("read", nargs="?", help="add: the read, YYYY-MM-DD/SYMBOL")

    sub.add_parser("blocks")

    mn = sub.add_parser("mine", parents=[answer], help="your own stocks, which the bot doesn't buy: held, or sold in the "
                                                       "last 30 days")
    mn.add_argument("action", nargs="?", choices=["show", "save"], default="show",
                    help="show: each one and why; save: what was read about your trades (JSON, see fineprint/mine.py)")

    w = sub.add_parser("wash", help="the bot's losing sales and their 30-day windows: list them, or log one by hand")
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
    h.add_argument("stage", choices=["pre", "post", "ran", "agent"])

    # These steps used to be `fp drift ...`: a session that started before the rename still sells and moves stops with that.
    # Only the steps: `fp drift*` is on the allow list, and `fp peak reset` and the like must not be reachable through it.
    old = sys.argv[1:2] == ["drift"] and sys.argv[2:3] and sys.argv[2] in STEPS
    args = p.parse_args(sys.argv[2:] if old else None)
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
    {**dict.fromkeys(STEPS, cmd_strategy), "news": cmd_news, "read": cmd_read,
     "graveyard": cmd_graveyard, "quant": cmd_quant, "rank": cmd_rank, "scan": cmd_scan, "blocks": cmd_blocks,
     "mine": cmd_mine, "wash": cmd_wash, "record": cmd_record,
     "lock": cmd_lock, "peak": cmd_peak, "init": cmd_init,
     "sync": cmd_sync, "site": cmd_site, "paper": cmd_paper, "run": cmd_run, "exam": cmd_exam}[args.cmd](args)
