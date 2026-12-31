"""The strategy end to end on a temporary folder: the agents' answers, what code refuses, the orders, and the exits."""

import contextlib
import io
import json
import shutil
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

import fineprint
from fineprint import exits, guardrails, hook, mine, outcomes, paper, reads, record, sessions, setupstop, strategy, washlog
from tests import template_guardrails
from tests.test_reads import form

DAY = date(2026, 12, 8)  # a Tuesday
QUOTE = (99.9, 100.0)


def at(day: date, hhmm: str = "15:20") -> datetime:
    return datetime.fromisoformat(f"{day}T{hhmm}").replace(tzinfo=guardrails.ET)


def flat(first: date, last: date, px=100.0) -> dict:
    out, d = {}, first
    while d <= last:
        if sessions.is_session(d):
            out[d.isoformat()] = {"open": px, "low": px, "close": px, "adj": px, "volume": 1e6, "split": 0.0}
        d += timedelta(days=1)
    return out


class Fake(strategy.Look):
    """Every stock trades flat at $100; tests change what they need."""

    def __init__(self):
        self.now, self.price, self.report, self.bars, self.company = None, 100.0, None, {}, {"sector": "Tech"}

    def daily(self, symbol, first):  # like Yahoo, a split changes every price before it
        days = flat(first, self.now.date())
        days.update({d: b for d, b in self.bars.get(symbol, {}).items() if d in days})
        for s in [d for d in days if days[d]["split"]]:
            days.update({d: {k: v / days[s]["split"] if k in ("open", "low", "close", "adj") else v
                             for k, v in b.items()} for d, b in days.items() if d < s})
        return days

    def last(self, symbol):
        return self.price and (self.price, self.now)

    def fundamentals(self, symbol):
        return self.company

    def earnings(self, symbol):
        return self.report

    def news(self, symbol, hours):
        return {"filings": [{"form": "424B5", "accepted": "2026-11-02T08:00:00", "url": "u"}], "news": []}


def bar(day: date, **kw) -> dict:
    return {day.isoformat(): {"open": 100.0, "low": 100.0, "close": 100.0, "adj": 100.0, "volume": 1e6, "split": 0.0, **kw}}


class Case(unittest.TestCase):
    def setUp(self):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d)
        self.at = strategy.Places(d / "logs", d / "reads", d / "plans.json", d / "logs" / "journal.jsonl", d / "paper.json")
        self.look, self.cfg = Fake(), template_guardrails()
        paper.start(10_000, self.at.paper, now="2026-12-08T06:00:00")
        self.go(DAY)

    def go(self, day: date, hhmm: str = "15:20"):
        """Move the clock: the paper account and the plans stamp their rows with it too."""
        self.now = self.look.now = at(day, hhmm)
        for target, value in ((guardrails, "now_et"), (paper, "_now")):
            p = mock.patch.object(target, value, (lambda: self.now) if value == "now_et" else
                                  (lambda: self.now.replace(tzinfo=None).isoformat(timespec="seconds")))
            p.start()
            self.addCleanup(p.stop)
        clock = mock.Mock(wraps=datetime, now=lambda tz=None: self.now if tz else self.now.replace(tzinfo=None))
        clock.fromisoformat = datetime.fromisoformat
        for module in (exits, strategy):
            p = mock.patch.object(module, "datetime", clock)
            p.start()
            self.addCleanup(p.stop)

    def read(self, sym="ORCL", **kw):
        return reads.save(form(ticker=sym, **kw), self.now.date(), self.at.reads)["id"]

    def decision(self, rid, **kw):
        return {"read": rid, "case_against": "the raise is small", "p_beats_spy": 0.46 if kw.get("verdict") == "pass" else 0.58, "earnings_plan": "sell_before",
                "verdict": "buy", "why": "guidance raised 8%, stock up 3%",
                "aspects": {a: {"lean": "for", "why": "looked"} for a in strategy.ASPECTS}, **kw}

    def decide(self, sym="ORCL", **kw):
        rid = self.read(sym)
        strategy.facts(rid, self.now, self.at, self.look)
        strategy.decide(self.decision(rid, **kw), self.now, self.at)
        return strategy.settle(self.now, self.at)

    def buy(self, sym="ORCL", quote=QUOTE):
        return strategy.buy(sym, quote, self.now, self.at, self.look, self.cfg)

    def exits(self, **quotes):
        return strategy.run_exits(quotes, self.now, self.at, self.look, self.cfg)

    def held(self):
        return paper.load(self.at.paper)["positions"]


class Finder(Case):
    def test_logs_what_it_chose_and_what_it_left_out(self):
        got = strategy.find({"candidates": [{"symbol": "orcl", "source": "sec", "why": "raised guidance"}],
                          "left_out": [{"symbol": "MU", "source": "scan", "why": "no news"}]}, self.now, self.at)
        self.assertEqual(got, {"to_read": ["ORCL"], "left_out": 1})
        # the afternoon can pick up what the morning left out, but never logs a stock twice
        again = strategy.find({"candidates": [{"symbol": "MU", "source": "wires", "why": "a contract"},
                                           {"symbol": "ORCL", "source": "sec", "why": "again"}]}, self.now, self.at)
        self.assertEqual(again["to_read"], ["MU"])

    def test_refuses_funds_unknown_sources_and_too_many(self):
        for row in ({"symbol": "TQQQ", "source": "scan", "why": "x"}, {"symbol": "MU", "source": "a tip", "why": "x"},
                    {"symbol": "MU", "source": "scan", "why": " "}, {"symbol": "../x", "source": "scan", "why": "x"}):
            with self.assertRaises(ValueError):
                strategy.find({"candidates": [row]}, self.now, self.at)
        many = [{"symbol": f"A{i}", "source": "scan", "why": "x"} for i in range(strategy.MAX_FINDS + 1)]
        with self.assertRaisesRegex(ValueError, "the most is"):
            strategy.find({"candidates": many}, self.now, self.at)
        self.assertEqual(strategy.load("finds", self.at), [])


class TheFeed(Case):
    def narrow(self, prices=None, stocks=("ORCL", "PENNY", "SPY", "TQQQ", "MINE", "MU")):
        feed = {"stocks": {s: [f"sec, {s}"] for s in stocks}, "sources": {"sec": 6}}
        with mock.patch.object(strategy.mine, "among", lambda s, d, logs: {"MINE": "you hold it"}):
            return strategy.narrow(feed, self.now, {"SPY": "S&P 500"}, prices or (lambda s: {"PENNY": 2.0, "ORCL": 100.0}), self.at)

    def test_leaves_out_what_code_would_refuse(self):
        got = self.narrow()
        self.assertEqual(set(got["stocks"]), {"ORCL", "MU"})  # MU has no price there, so it stays
        self.assertEqual(got["dropped"], {"blocked": 1, "yours, or sold at a loss lately": 1, "a leveraged fund": 1, "under $5": 1})
        self.assertEqual(got["sources"], {"sec": 6})

        def down(symbols):
            raise ConnectionError("down")
        got = self.narrow(down)
        self.assertIn("PENNY", got["stocks"])
        self.assertIn("ConnectionError", got["dropped"]["price_check"])

    def test_draws_the_control_group_once_a_day_and_scores_the_finder_against_it(self):
        with mock.patch.object(strategy, "CONTROL", 2):
            got = self.narrow()
            self.assertNotIn("control", str(got))  # the finder isn't told
            self.narrow(stocks=("NKE", "KO", "PEP"))
        drawn = strategy.load("control", self.at)
        self.assertEqual({r["symbol"] for r in drawn}, {"ORCL", "MU"})
        self.assertEqual({r["rules"] for r in drawn}, {reads.RULES})
        strategy.find({"candidates": [{"symbol": "ORCL", "source": "sec", "why": "x"}]}, self.now, self.at)
        self.go(sessions.after(DAY, 20), "16:30")
        outcomes.run(self.now, self.at, self.look)
        rows = {r["id"] for r in strategy.load("followed", self.at)}
        self.assertIn(f"{DAY}/MU#control", rows)
        with mock.patch.object(outcomes, "MIN_GROUP", 1), mock.patch.object(outcomes, "difference", lambda rows: sorted(rows)):
            finder = outcomes.summary(self.at, self.look)["finder"]
        self.assertEqual([(d, p) for d, p, _ in finder["against_chance"]["against_the_rest"]], [(DAY.isoformat(), False), (DAY.isoformat(), True)])


class Decider(Case):
    def test_the_facts_leave_out_what_the_reader_thinks(self):
        f = strategy.facts(self.read(summary="great news"), self.now, self.at, self.look)
        self.assertFalse(set(reads.OPINIONS) & set(f["news"]))
        self.assertIn("quotes", f["news"])
        self.assertEqual(f["price"]["since_the_news_pct"], 0.0)
        self.assertEqual(f["share_sales_registered_lately"], ["424B5 2026-11-02"])
        self.assertNotIn("missing", f)

    def test_a_failed_lookup_is_named_not_guessed(self):
        self.look.fundamentals = mock.Mock(side_effect=ConnectionError("down"))
        f = strategy.facts(self.read(), self.now, self.at, self.look)
        self.assertNotIn("company", f)
        self.assertIn("company: ConnectionError", f["missing"][0])

    def test_an_earnings_report_inside_the_hold_is_flagged(self):
        self.look.report = sessions.after(DAY, strategy.HOLD)
        self.assertTrue(strategy.facts(self.read(), self.now, self.at, self.look)["earnings_report"]["inside_the_hold"])
        self.look.report = sessions.after(DAY, strategy.HOLD + 1)
        self.assertFalse(strategy.facts(self.read("MU"), self.now, self.at, self.look)["earnings_report"]["inside_the_hold"])

    def test_waiting_reads_are_real_news_from_today_or_the_last_session(self):
        old = self.read("OLD")
        self.go(sessions.after(DAY, 1))
        self.read("NONE", catalyst_type="none_found")
        self.read("DULL", materiality=1)
        self.read("NEW", materiality=2)
        self.assertEqual(strategy.decidable(self.now, self.at), [old, "2026-12-09/NEW"])
        self.go(sessions.after(DAY, 2))
        self.assertNotIn(old, strategy.decidable(self.now, self.at))

    def test_a_decision_needs_the_facts_a_case_against_and_every_aspect_and_is_made_once(self):
        rid = self.read()
        with self.assertRaisesRegex(ValueError, "look at the facts first"):
            strategy.decide(self.decision(rid), self.now, self.at)
        strategy.facts(rid, self.now, self.at, self.look)
        for bad in ({"case_against": ""}, {"aspects": {}}, {"p_beats_spy": 58}, {"verdict": "maybe"}, {"earnings_plan": None}):
            with self.assertRaises(ValueError):
                strategy.decide(self.decision(rid, **bad), self.now, self.at)
        strategy.decide(self.decision(rid), self.now, self.at)
        strategy.settle(self.now, self.at)
        with self.assertRaisesRegex(ValueError, "isn't waiting"):
            strategy.decide(self.decision(rid), self.now, self.at)

    def test_a_verdict_has_to_fit_its_chance(self):
        rid = self.read()
        strategy.facts(rid, self.now, self.at, self.look)
        for verdict, p in (("buy", 0.5), ("buy", 0.3), ("pass", 0.51)):
            with self.assertRaisesRegex(ValueError, f"{verdict} at {p} doesn't fit"):
                strategy.decide(self.decision(rid, verdict=verdict, p_beats_spy=p), self.now, self.at)
        self.assertEqual(strategy.decide(self.decision(rid, verdict="pass", p_beats_spy=0.5), self.now, self.at)["verdict"], "pass")

    def test_a_list_is_saved_whole_or_not_at_all_and_can_be_fixed_and_sent_again(self):
        rids = [self.read(s) for s in "ABC"]
        for rid in rids:
            strategy.facts(rid, self.now, self.at, self.look)
        good = [self.decision(rid) for rid in rids]
        with self.assertRaisesRegex(ValueError, "nothing was saved.*B: earnings_plan.*C: buy at 0.4"):  # both named at once
            strategy.decide_all([good[0], {**good[1], "earnings_plan": "x"}, {**good[2], "p_beats_spy": 0.4}], self.now, self.at)
        with self.assertRaisesRegex(ValueError, "twice"):
            strategy.decide_all([good[0], good[0]], self.now, self.at)
        with self.assertRaisesRegex(ValueError, "JSON object"):
            strategy.decide_all([good[0], "B"], self.now, self.at)
        self.assertEqual(strategy.load("answers", self.at), [])
        self.assertEqual([r["symbol"] for r in strategy.decide_all(good, self.now, self.at)], ["A", "B", "C"])

    def test_every_answer_says_which_rules_and_code_it_came_from(self):
        with mock.patch.object(strategy, "_version", lambda: {"rules": "r1", "code": "abc1234"}):
            strategy.find({"candidates": [{"symbol": "ORCL", "source": "sec", "why": "x"}]}, self.now, self.at)
            self.decide()
        for log in ("finds", "answers", "decisions"):
            self.assertEqual([(r["rules"], r["code"]) for r in strategy.load(log, self.at)], [("r1", "abc1234")], log)


class Buying(Case):
    def test_buys_a_twentieth_with_a_plan_a_resting_stop_and_a_journal_entry(self):
        self.decide()
        got = self.buy()
        self.assertEqual((got["shares"], got["price"], got["stop"], got["cost"]), (5.0, 100.0, 75.0, 500.0))
        self.assertEqual(got["sells_on"], "2027-01-07")  # 20 sessions, over Christmas and New Year
        plan = exits.open_plans(exits.load(self.at.plans))[0]
        self.assertEqual((plan["hold"], plan["earnings"]), (20, "sell_before"))
        stop = [o for o in paper.load(self.at.paper)["orders"] if o["state"] == "open"]
        self.assertEqual([(o["side"], o["type"], o["stop"], o["qty"]) for o in stop], [("sell", "stop_market", 75.0, 5.0)])
        entry = json.loads(self.at.journal.read_text().splitlines()[0])
        self.assertEqual((entry["type"], entry["source"], entry["paper"]), ("shares", "read:2026-12-08/ORCL", True))
        self.assertEqual(self.buy()["refused"], ["already held"])

    def test_never_without_paper_trading(self):
        self.decide()
        self.at.paper.write_text(json.dumps({**paper.load(self.at.paper), "active": False}))
        with self.assertRaisesRegex(ValueError, "never places live orders"):
            self.buy()

    def test_what_code_refuses(self):
        self.assertIn("no decision", self.buy()["refused"][0])
        self.decide(verdict="pass")
        self.assertIn("no decision", self.buy()["refused"][0])
        self.decide("MU")
        for quote, why in (((4.4, 4.5), "under $5"), ((98.0, 100.0), "apart"), ((110.0, 110.1), "last trade")):
            self.assertIn(why, " ".join(self.buy("MU", quote)["refused"]))
        self.look.price = None
        self.assertIn("no price from the last", self.buy("MU")["refused"][0])
        self.look.price, self.look.report = 100.0, sessions.after(DAY, 1)
        self.assertIn("it reports on", self.buy("MU")["refused"][0])
        self.look.report = None
        self.go(DAY, "11:00")
        self.assertIn("entry window", self.buy("MU")["refused"][0])
        self.assertEqual(self.held(), {})
        self.assertEqual(exits.load(self.at.plans), [])

    def test_the_best_pick_goes_first_unless_code_refused_it(self):
        self.decide("MU", p_beats_spy=0.55)
        self.decide("ORCL", p_beats_spy=0.62)
        with self.assertRaisesRegex(ValueError, "buy ORCL first"):
            self.buy("MU")
        self.assertEqual(strategy.load("refused", self.at), [])  # asking too early costs MU nothing
        self.assertIn("no quote from the last 2 minutes", self.buy("ORCL", None)["refused"][0])
        self.assertIn("bought", self.buy("MU"))
        self.assertIn("bought", self.buy("ORCL"))  # with a quote it still can be

    def test_a_thin_stock_and_a_halted_one_are_refused(self):
        with mock.patch.object(strategy, "MIN_DOLLAR_VOLUME", 1e9):
            self.decide()
            self.assertIn("traded a day is under", self.buy()["refused"][0])
        rid = self.read("MU", red_flags=["halt"])
        strategy.facts(rid, self.now, self.at, self.look)
        strategy.decide(self.decision(rid), self.now, self.at)
        strategy.settle(self.now, self.at)
        self.assertEqual(self.buy("MU")["refused"], ["halt"])

    def test_without_an_earnings_date_it_only_buys_to_hold_through(self):
        self.decide()
        self.decide("MU", earnings_plan="hold_through")
        self.look.earnings = mock.Mock(side_effect=ConnectionError)
        self.assertIn("couldn't be looked up", self.buy()["refused"][0])
        self.assertIn("bought", self.buy("MU"))

    def test_a_report_the_read_is_about_isnt_ahead(self):
        self.look.report = DAY  # Yahoo still lists this morning's report
        rid = self.read(catalyst_type="earnings", quality="operational")
        strategy.facts(rid, self.now, self.at, self.look)
        strategy.decide(self.decision(rid), self.now, self.at)
        strategy.settle(self.now, self.at)
        self.assertIn("bought", self.buy())
        self.assertEqual(self.exits()["sell_now"], {})

    def test_not_bought_back_on_the_decision_it_was_sold_after(self):
        self.decide()
        self.buy()
        self.go(sessions.after(DAY, 1))
        self.look.bars = {"ORCL": bar(self.now.date(), low=70.0)}
        self.assertEqual(self.exits()["did"][0]["price"], 75.0)
        self.assertEqual(self.buy()["refused"], ["the bot sold it at a loss on 2026-12-09, so not before 2027-01-09",
                                                 "sold since it was picked"])

    def test_slots_and_sectors(self):
        with mock.patch.object(strategy, "MAX_PER_SECTOR", 1):
            self.decide("A")
            self.buy("A")
            self.decide("B")
            self.assertIn("1 positions in Tech already", self.buy("B")["refused"])
        with mock.patch.object(strategy, "SLOTS", 1):
            self.assertIn("all 1 positions are in use", self.buy("B")["refused"])

    def test_the_daily_count_and_the_loss_stop_still_hold(self):
        for s in ("A", "B", "C", "D"):
            self.decide(s)
        for s in ("A", "B", "C"):
            self.assertIn("bought", self.buy(s))
        self.assertIn("already opened 3 positions today", self.buy("D")["refused"][0])
        self.assertFalse(exits.has_entry_plan("D", self.at.plans))

    def test_a_missed_run_is_made_up_the_next_session_and_no_later(self):
        self.decide()
        self.go(sessions.after(DAY, 2))
        self.assertIn("no decision", self.buy()["refused"][0])
        self.go(sessions.after(DAY, 1))
        self.assertIn("bought", self.buy())


class MoreResearch(Case):
    """Too little to buy sends the agents back; when that isn't enough either, the best pass is bought as a weak pick."""

    def search(self, *symbols):
        """The extra research: it's asked for, and the finder answers, with these or with nothing."""
        self.assertIsNotNone(strategy.more_research(self.now, self.at))
        strategy.find({"candidates": [{"symbol": s, "source": "search", "why": "x"} for s in symbols]}, self.now, self.at, wider=True)

    def test_the_wider_search_knows_what_was_chosen_and_whats_left_out(self):
        row = lambda s: {"symbol": s, "source": "scan", "why": "small move"}
        strategy.find({"candidates": [row("OLD")]}, self.now, self.at)
        for n, chosen in ((3, ["MU", "OLD"]), (4, ["MU"])):
            self.go(sessions.after(DAY, n))
            strategy.find({"candidates": [row("MU")], "left_out": [row("ABC")]}, self.now, self.at)
            got = strategy.seen(self.now, self.at)
            self.assertEqual((got["already_chosen"], got["can_still_be_read"]), (chosen, strategy.MAX_FINDS - 1))
            self.assertEqual(got["left_out_today"], [row("ABC")])
        strategy.find({"candidates": [row("ABC")]}, self.now, self.at, wider=True)
        self.assertEqual(strategy.seen(self.now, self.at)["left_out_today"], [])
        self.assertEqual([f["symbol"] for f in strategy.load("finds", self.at) if f.get("wider")], ["ABC"])

    def test_asks_for_more_until_two_picks_can_be_bought(self):
        self.go(DAY, "13:40")
        self.assertEqual(strategy.more_research(self.now, self.at), {"can_be_bought": [], "wanted": 2, "read_deeper": []})
        self.decide("A", verdict="pass", p_beats_spy=0.41)
        self.decide("B", verdict="pass", p_beats_spy=0.49, open_question="is the order new?")
        self.decide("C")
        got = strategy.more_research(self.now, self.at)
        self.assertEqual(got["can_be_bought"], ["C"])
        self.assertEqual(got["read_deeper"], [
            {"symbol": "B", "read": f"{DAY}/B", "question": "is the order new?"}, {"symbol": "A", "read": f"{DAY}/A", "question": None}])
        self.decide("D")
        self.assertIsNone(strategy.more_research(self.now, self.at))

    def test_a_pick_code_would_refuse_doesnt_count(self):
        self.decide("A")
        self.decide("B", verdict="pass")
        with mock.patch.object(strategy, "MIN_DOLLAR_VOLUME", 1e9):
            self.assertIn("under", strategy.settle(self.now, self.at)[0]["cant_buy"][0])
            self.assertEqual(strategy.more_research(self.now, self.at), {"can_be_bought": [], "wanted": 2, "read_deeper": []})

    def test_a_pick_under_the_lowest_price_doesnt_count_but_can_still_be_bought(self):
        self.decide("A")
        self.look.bars["CHEAP"] = bar(DAY, close=4.92)
        self.decide("CHEAP", p_beats_spy=0.7)
        self.assertEqual(strategy.more_research(self.now, self.at)["can_be_bought"], ["A"])
        self.assertEqual(strategy.ready(self.now, self.at), ["CHEAP", "A"])
        self.look.price = 4.92
        self.assertEqual(self.buy("CHEAP", (4.91, 4.92))["refused"], ["$4.92 is under $5"])  # the limit itself is as it was
        self.look.price = 5.0
        self.assertIn("bought", self.buy("CHEAP", (4.99, 5.0)))  # back at the limit
        self.assertIsNone(strategy.more_research(self.now, self.at))  # one bought and one left make two

    def test_a_pick_at_the_lowest_price_counts(self):
        self.decide("A")
        self.look.bars["EDGE"] = bar(DAY, close=strategy.MIN_PRICE)
        self.decide("EDGE")
        self.assertIsNone(strategy.more_research(self.now, self.at))

    def test_a_full_account_needs_no_research(self):
        self.decide("A")
        self.buy("A")
        with mock.patch.object(strategy, "SLOTS", 1):
            self.assertIsNone(strategy.more_research(self.now, self.at))
            self.go(sessions.after(DAY, 1))
            self.assertIn("every slot", strategy.best_left(self.now, self.at)["why"])

    def test_a_deeper_read_is_judged_again_and_the_last_answer_counts(self):
        self.decide("A", verdict="pass")
        self.assertEqual(strategy.decidable(self.now, self.at), [])
        rid = reads.save(form(ticker="A", quotes=["the order is new"]), DAY, self.at.reads, replace=True)["id"]
        self.assertEqual(strategy.decidable(self.now, self.at), [rid])
        strategy.facts(rid, self.now, self.at, self.look)
        strategy.decide(self.decision(rid), self.now, self.at)
        self.assertEqual([(d["symbol"], d["verdict"]) for d in strategy.settle(self.now, self.at)], [("A", "buy")])
        self.assertEqual(len(strategy.load("decisions", self.at)), 2)
        self.assertIn("bought", self.buy("A"))

    def test_older_news_is_priced_from_the_day_it_could_first_move_the_stock(self):
        news_day = sessions.before(sessions.before(DAY))
        self.look.bars = {"A": {d: {**b, "close": 120.0} for d, b in flat(news_day, DAY).items()}}
        self.assertEqual(strategy.facts(self.read("A"), self.now, self.at, self.look)["price"]["since_the_news_pct"], 0.0)
        got = strategy.facts(self.read("B"), self.now, self.at, self.look)
        self.assertEqual(got["news"]["first_session"], DAY.isoformat())
        rid = reads.save(form(ticker="A", first_session=news_day.isoformat()), DAY, self.at.reads, replace=True)["id"]
        got = strategy.facts(rid, self.now, self.at, self.look)
        self.assertEqual((got["price"]["since_the_news_pct"], got["news"]["first_session"]), (20.0, news_day.isoformat()))

    def test_the_best_pass_is_bought_and_marked_weak(self):
        self.decide("A", verdict="pass", p_beats_spy=0.41, why="mostly priced in")
        self.decide("B", verdict="pass", p_beats_spy=0.49, why="a small order")
        self.go(DAY, "14:50")
        with self.assertRaisesRegex(ValueError, "entry window"):  # there's still time for research
            strategy.best_left(self.now, self.at)
        self.go(DAY)
        self.assertIn("no decision", self.buy("B")["refused"][0])
        self.at.logs.joinpath("refused.jsonl").unlink()
        self.search()
        self.assertEqual(strategy.best_left(self.now, self.at)["weak_pick"], "B")
        self.assertIn("buy these first: B", strategy.best_left(self.now, self.at)["why"])
        got = self.buy("B")
        self.assertEqual((got["bought"], got["cost"], got["weak"]), ("B", 500.0, True))
        entry = json.loads(self.at.journal.read_text().splitlines()[0])
        self.assertEqual((entry["thesis"], entry["weak"], entry["confidence"]),
                         ("[fine-print] weak pick, the decider passed: a small order", True, 0.49))
        self.assertEqual(strategy.review_facts(self.now, self.at, self.look)["holdings"][0]["bought_because"],
                         "weak pick, the decider passed: a small order")
        self.assertEqual(strategy.best_left(self.now, self.at), {"weak_pick": None, "why": "bought today already"})
        self.assertEqual([d["verdict"] for d in strategy.load("answers", self.at)], ["pass", "pass"])  # its answers stand

    def test_a_weak_pick_has_to_be_close_and_free_of_serious_flags(self):
        self.decide("FAR", verdict="pass", p_beats_spy=0.44)
        self.search()
        self.assertIn("none of the 1 passes", strategy.best_left(self.now, self.at)["why"])
        for flag in sorted(strategy.WEAK_NEVER):
            rid = self.read(flag[:4].upper(), red_flags=[flag])
            strategy.facts(rid, self.now, self.at, self.look)
            strategy.decide(self.decision(rid, verdict="pass", p_beats_spy=0.5), self.now, self.at)
        strategy.settle(self.now, self.at)
        self.assertIsNone(strategy.best_left(self.now, self.at)["weak_pick"])
        rid = self.read("NEAR", red_flags=["dilution"])  # weighed by the decider, and no bar on its own
        strategy.facts(rid, self.now, self.at, self.look)
        strategy.decide(self.decision(rid, verdict="pass", p_beats_spy=0.45), self.now, self.at)
        strategy.settle(self.now, self.at)
        self.assertEqual(strategy.best_left(self.now, self.at)["weak_pick"], "NEAR")

    def test_no_weak_pick_while_a_real_one_is_left(self):
        self.decide("A")
        self.decide("B", verdict="pass")
        self.assertIn("buy these first: A", strategy.best_left(self.now, self.at)["why"])
        self.assertIn("refused", self.buy("A", (90.0, 100.0)))
        self.search()
        self.assertEqual(strategy.best_left(self.now, self.at)["weak_pick"], "B")

    def test_what_the_research_found_is_judged_first(self):
        self.decide("A", verdict="pass")
        self.search("NEW")
        self.read("NEW")
        self.assertEqual(strategy.best_left(self.now, self.at)["why"], "judge these first: 2026-12-08/NEW")
        self.go(DAY, "15:51")  # nobody judged it in time: a trade doesn't wait for it any longer
        self.assertEqual(strategy.best_left(self.now, self.at)["weak_pick"], "A")

    def test_never_a_weak_pick_before_the_extra_research(self):
        strategy.find({"candidates": []}, self.now, self.at, wider=True)  # the morning's wider search isn't it
        self.decide("A", verdict="pass", p_beats_spy=0.49)
        got = strategy.best_left(self.now, self.at)
        self.assertEqual((got["weak_pick"], got["why"]), (None, "the extra research comes first"))
        self.assertEqual(got["more_research"]["read_deeper"][0]["symbol"], "A")
        self.assertIn("no decision", self.buy("A")["refused"][0])
        self.search("NEW")
        self.assertIsNone(strategy.more_research(self.now, self.at))  # one extra round a day
        self.decide("NEW", p_beats_spy=0.56)  # it found a real buy, so there's no weak pick
        self.assertIn("buy these first: NEW", strategy.best_left(self.now, self.at)["why"])
        self.go(sessions.after(DAY, 1))
        self.decide("B", verdict="pass")
        self.assertIsNotNone(strategy.more_research(self.now, self.at))  # NEW is one pick left over, and two are wanted

    def test_every_check_still_holds_for_a_weak_pick_and_a_refusal_gives_the_next(self):
        self.decide("A", verdict="pass", p_beats_spy=0.49)
        self.decide("B", verdict="pass", p_beats_spy=0.45)
        rid = self.read("C", red_flags=["halt"])
        strategy.facts(rid, self.now, self.at, self.look)
        strategy.decide(self.decision(rid, verdict="pass", p_beats_spy=0.5), self.now, self.at)
        strategy.settle(self.now, self.at)
        self.search()
        self.assertEqual(strategy.best_left(self.now, self.at)["weak_pick"], "A")  # never the halted one
        self.assertIn("apart", self.buy("A", (90.0, 100.0))["refused"][0])
        self.assertEqual(strategy.best_left(self.now, self.at)["weak_pick"], "B")
        self.look.price = None
        self.assertIn("no price from the last", self.buy("B")["refused"][0])
        self.assertIn("nothing that was judged", strategy.best_left(self.now, self.at)["why"])
        self.assertEqual(self.held(), {})

    def test_a_loss_stop_ends_the_day(self):
        self.decide("A", verdict="pass", p_beats_spy=0.49)
        self.decide("B", verdict="pass")
        self.cfg["limits"]["max_new_positions_per_day"] = 0
        self.search()
        strategy.best_left(self.now, self.at)
        self.assertIn("already opened", self.buy(strategy.settle(self.now, self.at)[0]["symbol"])["refused"][0])
        self.assertEqual(strategy.best_left(self.now, self.at)["weak_pick"], None)
        self.assertIn("account limit", strategy.best_left(self.now, self.at)["why"])

    def test_a_weak_pick_counts_only_on_its_day_and_nothing_judged_means_no_buy(self):
        self.search()
        self.assertIn("nothing that was judged", strategy.best_left(self.now, self.at)["why"])
        self.decide("A", verdict="pass")
        strategy.best_left(self.now, self.at)
        self.go(sessions.after(DAY, 1))
        self.assertEqual(strategy.settle(self.now, self.at), [])
        self.assertIn("no decision", self.buy("A")["refused"][0])

    def test_the_score_keeps_weak_picks_out_of_the_deciders_buys(self):
        self.decide("A")
        self.buy("A")
        self.go(sessions.after(DAY, 1))
        self.decide("B", verdict="pass")
        self.search()
        strategy.best_left(self.now, self.at)
        self.assertIn("bought", self.buy("B"))
        end = sessions.after(DAY, 21)
        self.look.bars = {"B": bar(end, adj=90.0)}
        self.go(sessions.after(end, 1))
        outcomes.run(self.now, self.at, self.look)
        got = outcomes.summary(self.at, self.look)["decider"]
        self.assertEqual((got["buys"]["n"], got["buys"]["vs_spy_pct"]), (1, 0.0))
        self.assertEqual((got["weak_picks"]["n"], got["weak_picks"]["vs_spy_pct"]), (1, -10.0))

    def test_a_pick_left_out_before_the_buy_is_logged_once_a_day_with_the_reason(self):
        self.decide("A")
        self.decide("B", verdict="pass")
        self.assertEqual(strategy.log_dropped(self.now, self.at), [])  # A can still be bought, and B was never a pick
        with mock.patch.object(strategy, "MIN_DOLLAR_VOLUME", 1e9):
            row, = strategy.log_dropped(self.now, self.at)
            self.assertEqual((row["symbol"], row["read"], row["dropped"]), ("A", f"{DAY}/A", True))
            self.assertIn("traded a day is under", row["why"][0])
            self.assertEqual(strategy.log_dropped(self.now, self.at), [])
            self.assertEqual(strategy.load("refused", self.at), [row])
            self.assertFalse(any(r.get("account") for r in strategy._refused_today(self.now, self.at)))  # it never ends the day's buying

    def test_a_pick_that_was_bought_isnt_a_dropped_one(self):
        self.decide("A")
        self.buy("A")
        with mock.patch.object(strategy, "MIN_DOLLAR_VOLUME", 1e9):
            self.assertEqual(strategy.log_dropped(self.now, self.at), [])
            strategy.sell("A", QUOTE, self.now, self.at, self.look, self.cfg, why="x")
            self.assertEqual(strategy.log_dropped(self.now, self.at), [])


class Exits(Case):
    def setUp(self):
        super().setUp()
        self.decide()
        self.buy()

    def test_holds_twenty_sessions_then_sells(self):
        self.go(sessions.after(DAY, 19))
        got = self.exits()
        self.assertEqual((got["sell_now"], got["held"][0]["sessions"]), ({}, 19))
        self.go(sessions.after(DAY, 20), "09:00")
        self.assertEqual(self.exits()["sell_now"], {"ORCL": ["HOLD_DONE"]})  # the market is shut: it only says so
        self.go(sessions.after(DAY, 20))
        self.assertIn("ORCL", self.held())
        self.look.price = 110.0
        got = self.exits(ORCL=(110.0, 110.1))
        self.assertEqual((got["did"][0]["price"], got["did"][0]["pnl"], got["held"]), (110.0, 50.0, []))
        self.assertEqual((self.held(), exits.open_plans(exits.load(self.at.plans))), ({}, []))
        last = json.loads(self.at.journal.read_text().splitlines()[-1])
        self.assertEqual((last["action"], last["pnl"], last["pnl_pct"]), ("exit", 50.0, 10.0))
        self.assertFalse([o for o in paper.load(self.at.paper)["orders"] if o["state"] == "open"])

    def test_a_missed_exit_sells_at_the_next_run(self):
        self.go(sessions.after(DAY, 23))
        self.assertEqual(self.exits(ORCL=QUOTE)["did"][0]["sold"], "ORCL")

    def test_sells_the_session_before_a_report(self):
        self.look.report = sessions.after(DAY, 4)
        self.go(sessions.after(DAY, 2))
        self.assertEqual(self.exits()["sell_now"], {})
        self.go(sessions.after(DAY, 3))
        self.assertEqual(self.exits()["sell_now"], {"ORCL": ["EARNINGS_SOON"]})

    def test_the_stop_fills_at_the_stop_or_at_the_open_after_a_gap(self):
        self.decide("MU")
        self.buy("MU")
        day = sessions.after(DAY, 1)
        self.look.bars = {"ORCL": bar(day, low=74.0, open=90.0), "MU": bar(day, low=50.0, open=60.0)}
        self.go(day)
        self.assertEqual({d["sold"]: d["price"] for d in self.exits()["did"]}, {"ORCL": 75.0, "MU": 60.0})
        self.assertEqual(self.held(), {})

    def test_the_stop_follows_the_highest_close_up_and_never_down(self):
        d = [sessions.after(DAY, n) for n in range(5)]
        self.look.bars = {"ORCL": {**bar(d[1], close=110.0), **bar(d[2], close=130.0, low=104.0), **bar(d[3], close=112.0, low=111.0),
                                   **bar(d[4], open=112.0, low=108.0, close=109.0)}}
        plan = lambda: exits.open_plans(exits.load(self.at.plans))[0]
        for day, stop in ((d[1], 82.5), (d[2], 110.5), (d[3], 110.5)):  # 25% under 110, then 15% under 130
            self.go(day)
            self.exits()  # during the session nothing moves: the day's close isn't in
            self.assertNotEqual(plan()["stop"], stop) if day != d[3] else None
            self.go(day, "16:10")
            self.exits()
            self.assertEqual(plan()["stop"], stop)
            self.assertEqual([o["stop"] for o in paper.load(self.at.paper)["orders"] if o["state"] == "open"], [stop])
        self.assertEqual([(r["from"], r["to"]) for r in strategy.load("stops", self.at)], [(75.0, 82.5), (82.5, 110.5)])
        self.go(d[4])
        self.assertEqual(self.exits()["did"][0]["price"], 110.5)

    def test_a_raised_stop_never_counts_against_an_earlier_day(self):
        """A stock that climbs has early prices below its later stops. Each day counts only against the stop it had."""
        closes = (101.0, 105.0, 112.0, 121.0, 122.0, 123.0, 124.0)
        days = [sessions.after(DAY, n + 1) for n in range(len(closes))]
        self.look.bars = {"ORCL": {k: v for d, c in zip(days, closes) for k, v in bar(d, open=c, low=c - 4, close=c).items()}}
        for d in days:
            for hhmm in ("13:05", "16:15"):
                self.go(d, hhmm)
                self.exits()
                self.assertIn("ORCL", self.held(), f"sold on {d}")
        plan = exits.open_plans(exits.load(self.at.plans))[0]
        self.assertEqual(plan["stop"], 105.4)  # 15% under 124
        self.assertEqual([exits.stop_on(plan, d.isoformat()) for d in (DAY, *days)], [75.0, 75.0, 75.75, 78.75, 84.0, 102.85, 103.7, 104.55])
        # and the stop still works: the next day's low is measured against that day's own level
        last = sessions.after(days[-1], 1)
        self.look.bars["ORCL"].update(bar(last, open=110.0, low=105.0, close=106.0))
        self.go(last)
        self.assertEqual((self.exits()["did"][0]["price"], self.held()), (105.4, {}))

    def test_a_dip_that_recovered_isnt_a_stop_later(self):
        closes = (90.0, 83.0, 95.0, 111.0, 112.0, 113.0)
        days = [sessions.after(DAY, n + 1) for n in range(len(closes))]
        self.look.bars = {"ORCL": {k: v for d, c in zip(days, closes) for k, v in bar(d, open=c, low=c - 1, close=c).items()}}
        for d in days:
            self.go(d, "16:15")
            self.exits()
        self.assertIn("ORCL", self.held())

    def test_a_missed_run_still_sells_at_the_stop_that_day_had(self):
        d = [sessions.after(DAY, n) for n in range(5)]
        self.look.bars = {"ORCL": {**bar(d[1], close=110.0), **bar(d[2], open=110.0, low=109.0, close=120.0)}}
        for day in (d[1], d[2]):
            self.go(day, "16:10")
            self.exits()
        # nobody ran on d[3], when it fell through that day's stop (15% under 120), and on d[4] it's back
        self.look.bars["ORCL"].update({**bar(d[3], open=115.0, low=101.0, close=118.0), **bar(d[4], open=118.0, low=117.0, close=119.0)})
        self.go(d[4])
        sold = self.exits()["did"][0]
        self.assertEqual((sold["price"], sold["why"]), (102.0, f"safety stop on {d[3]}"))

    def test_a_failed_earnings_lookup_uses_the_last_known_date(self):
        self.look.report = sessions.after(DAY, 4)
        self.exits()
        self.look.earnings = mock.Mock(side_effect=ConnectionError)
        self.go(sessions.after(DAY, 3))
        self.assertEqual(self.exits()["sell_now"], {"ORCL": ["EARNINGS_SOON"]})

    def test_a_blocked_holding_keeps_its_stop_and_never_stops_the_rest(self):
        self.decide("MU")
        self.buy("MU")
        self.cfg["blocked"] = [{"name": "x", "symbols": ["ORCL"], "until": ""}]
        self.go(sessions.after(DAY, 20))
        self.assertIn("its stop still stands", self.exits(ORCL=QUOTE)["did"][0]["refused"][0])
        paper.cancel("ORCL", self.at.paper)
        self.look.bars = {s: bar(self.now.date(), low=60.0) for s in ("ORCL", "MU")}
        did = self.exits()["did"]
        self.assertIn("no safety stop", did[0])
        self.assertEqual(did[1]["sold"], "MU")

    def test_a_stock_that_stops_trading_is_named(self):
        self.look.daily = lambda sym, first: flat(first, DAY)
        self.go(sessions.after(DAY, 4))
        self.assertIn("none since 2026-12-08", self.exits()["held"][0]["no_prices"])

    def test_only_a_stock_that_stopped_trading_sells_at_a_given_price(self):
        def sell(**kw):
            return strategy.sell("ORCL", None, self.now, self.at, self.look, self.cfg, **kw)
        self.go(sessions.after(DAY, 4))
        strategy.review({"holdings": [{"symbol": "ORCL", "verdict": "sell", "why": "the buyout closed", "source": "https://x"}]}, self.now, self.at)
        self.look.price = None
        self.assertIn("no quote", sell()["refused"][0])
        self.assertIn("needs a live quote", sell(price=130.0)["refused"][0])
        self.look.daily = lambda sym, first: flat(first, DAY)
        self.assertEqual(sell(price=130.0)["price"], 130.0)

    def test_a_position_from_another_strategy_is_reported(self):
        exits.close("ORCL", "x", self.at.plans)
        self.assertEqual(self.exits()["no_plan"], ["ORCL"])

    def test_a_split_is_carried_once_and_isnt_a_stop(self):
        day = sessions.after(DAY, 1)
        after = {k: 49.0 for k in ("open", "low", "close", "adj")}
        self.look.bars = {"ORCL": bar(day, **after, split=2.0)}
        self.look.price = 49.0
        self.go(day)
        for _ in range(2):
            got = self.exits()
        self.assertEqual((self.held()["ORCL"]["qty"], self.held()["ORCL"]["avg_cost"]), (10.0, 50.0))
        self.assertEqual(exits.open_plans(exits.load(self.at.plans))[0]["stop"], 37.5)
        self.assertEqual([o["stop"] for o in paper.load(self.at.paper)["orders"] if o["state"] == "open"], [37.5])
        self.assertEqual(got["value"], 9990.0)

    def test_puts_back_a_missing_stop_and_closes_a_plan_with_no_position(self):
        paper.cancel("ORCL", self.at.paper)
        exits.add_hold("MU", 100, 75, 20, "sell_before", "[fine-print] x", self.at.plans)
        got = self.exits()
        self.assertEqual(got["did"], ["ORCL: put its safety stop back", "MU: closed a plan with no position"])
        self.assertTrue([o for o in paper.load(self.at.paper)["orders"] if o["state"] == "open"])

    def test_a_quote_far_from_the_last_trade_doesnt_sell(self):
        self.go(sessions.after(DAY, 20))
        self.assertIn("away from the last trade", self.exits(ORCL=(80.0, 80.1))["did"][0]["refused"][0])
        self.assertIn("ORCL", self.held())

    def test_the_day_is_logged_once_after_the_close(self):
        self.assertIsNone(strategy.log_day(self.now, self.at, self.look)["logged"])
        self.go(DAY, "16:10")
        for _ in range(2):
            strategy.log_day(self.now, self.at, self.look)
        self.assertEqual(strategy.load("account", self.at), [{"date": "2026-12-08", "value": 10000.0, "cash": 9500.0, "open": 1}])


class Reviewer(Case):
    def setUp(self):
        super().setUp()
        self.decide()
        self.buy()
        self.go(sessions.after(DAY, 5))

    def answer(self, **kw):
        return {"holdings": [{"symbol": "ORCL", "verdict": "keep", "why": "nothing new", **kw}]}

    def sell(self):
        return strategy.sell("ORCL", QUOTE, self.now, self.at, self.look, self.cfg)

    def test_gets_the_reason_for_buying_and_the_news_since(self):
        h = strategy.review_facts(self.now, self.at, self.look)["holdings"][0]
        self.assertNotIn("pct", h)
        self.assertEqual((h["bought_because"], h["sessions"], h["sessions_left"]), ("guidance raised 8%, stock up 3%", 5, 15))
        self.assertNotIn("decide_now", h)
        self.assertIn("424B5", h["news_since"][0])
        self.assertIn("quotes", h["facts_then"]["news"])

    def test_sells_only_on_the_days_review_and_a_sale_needs_a_source(self):
        self.assertIn("didn't say to sell", self.sell()["refused"][0])
        for source in (None, "Reuters"):
            with self.assertRaisesRegex(ValueError, "source"):
                strategy.review(self.answer(verdict="sell", source=source), self.now, self.at)
        with self.assertRaisesRegex(ValueError, "no verdict on ORCL"):
            strategy.review({"holdings": []}, self.now, self.at)
        strategy.review(self.answer(verdict="sell", source="https://x", why="the customer cancelled"), self.now, self.at)
        self.assertEqual(self.sell()["why"], "reason broken: the customer cancelled")
        with self.assertRaisesRegex(ValueError, "already saved"):
            strategy.review(self.answer(), self.now, self.at)

    def test_the_review_can_swap_for_the_last_sessions_pick_and_no_older_one(self):
        self.decide("MU")
        with mock.patch.object(strategy, "SLOTS", 1):
            for n, left in ((6, ["MU"]), (7, [])):
                self.go(sessions.after(DAY, n))
                self.assertEqual([p["symbol"] for p in strategy.review_facts(self.now, self.at, self.look)["no_room_for"]], left)

    def test_can_raise_a_stop_but_not_lower_it(self):
        for bad in (70.0, 75.0, 90.01, 101.0):
            with self.assertRaisesRegex(ValueError, "raised stop"):
                strategy.review(self.answer(raise_stop=bad), self.now, self.at)
        strategy.review(self.answer(raise_stop=89.0), self.now, self.at)
        today, tomorrow = self.now.date(), sessions.after(self.now.date(), 1)
        self.look.bars = {"ORCL": {**bar(today, low=85.0), **bar(tomorrow, low=88.0)}}
        self.assertEqual(self.exits()["did"], [])  # today's low came before the change
        self.go(tomorrow)
        self.assertEqual(self.exits()["did"][0]["price"], 89.0)
        self.assertEqual(strategy.load("stops", self.at)[0]["why"], "reviewer: nothing new")

    def test_the_old_stop_holds_for_the_rest_of_the_day_it_was_raised(self):
        strategy.review(self.answer(raise_stop=89.0), self.now, self.at)
        self.look.bars = {"ORCL": bar(self.now.date(), low=70.0)}
        self.go(self.now.date(), "16:10")
        self.assertEqual(self.exits()["did"][0]["price"], 75.0)

    def test_two_raises_in_one_day_leave_that_day_its_own_stop(self):
        strategy.review(self.answer(raise_stop=89.0), self.now, self.at)
        self.look.bars = {"ORCL": bar(self.now.date(), low=85.0, close=130.0)}
        self.go(self.now.date(), "16:10")
        self.exits()  # the close raises it again, to 15% under 130
        self.assertEqual(exits.open_plans(exits.load(self.at.plans))[0]["stop"], 110.5)
        self.go(sessions.after(self.now.date(), 1), "13:05")
        self.look.bars["ORCL"].update(bar(self.now.date(), open=128.0, low=126.0, close=127.0))
        self.exits()
        self.assertIn("ORCL", self.held())

    def test_when_the_hold_is_up_it_extends_or_sells(self):
        self.go(sessions.after(DAY, 20))
        self.assertEqual(self.exits()["sell_now"], {"ORCL": ["HOLD_DONE"]})
        self.assertIn("price", strategy.review_facts(self.now, self.at, self.look)["holdings"][0]["decide_now"])
        with self.assertRaisesRegex(ValueError, "extend or sell"):
            strategy.review(self.answer(), self.now, self.at)
        for verdict, p in (("extend", None), ("extend", 0.5), ("sell", 0.6), ("sell", "low")):
            with self.assertRaisesRegex(ValueError, "p_beats_spy"):
                strategy.review(self.answer(verdict=verdict, p_beats_spy=p), self.now, self.at)
        strategy.review(self.answer(verdict="extend", p_beats_spy=0.6), self.now, self.at)
        self.assertEqual(self.exits(ORCL=QUOTE)["held"][0]["sessions"], 20)
        self.go(sessions.after(DAY, 30))
        self.assertEqual(self.exits()["sell_now"], {"ORCL": ["HOLD_DONE"]})
        strategy.review(self.answer(verdict="sell", p_beats_spy=0.4), self.now, self.at)
        self.assertTrue(self.sell()["why"].startswith("not extended"))
        self.go(sessions.after(DAY, 41), "16:10")
        self.look.daily = lambda sym, first: flat(first, self.now.date(), 100.0) if sym == "SPY" else {
            d: {**b, "adj": 100.0 + n} for n, (d, b) in enumerate(flat(first, self.now.date()).items())}
        outcomes.run(self.now, self.at, self.look)  # it rose after both, so the chances were 0.6 and 0.4 of what happened
        self.assertEqual(outcomes.summary(self.at, self.look)["reviewer"]["chance_score"], 0.26)
        self.assertEqual({k: v[2] for k, v in outcomes.followed(self.at).items() if "#" in k and "decided" not in k},
                         {"2027-01-07/ORCL#extended": (10,), "2027-01-22/ORCL#not_extended": (10,)})
        self.assertEqual(outcomes.trades(self.now, self.at, self.look), {"logged": 1})
        self.assertEqual(outcomes.summary(self.at, self.look)["exits"]["held_past_20"],
                         {"n": 1, "pct": -0.1, "fixed_stop_pct": 0.0, "just_held_pct": 0.0})

    def test_a_swap_needs_a_full_account_and_todays_pick(self):
        self.decide("MU")
        swap = {**self.answer(), "swap": {"out": "ORCL", "in": "MU", "why": "far more news, same price"}}
        with self.assertRaisesRegex(ValueError, "every slot in use"):
            strategy.review(swap, self.now, self.at)
        self.cfg["limits"].update(max_order_pct=100, max_daily_deployed_pct=200)
        with mock.patch.object(strategy, "SLOTS", 1), mock.patch.object(strategy, "MIN_DOLLAR_VOLUME", 1e9):
            with self.assertRaisesRegex(ValueError, "no room"):  # code would refuse it, so nothing is sold for it
                strategy.review(swap, self.now, self.at)
        with mock.patch.object(strategy, "SLOTS", 1):
            self.assertEqual(strategy.review_facts(self.now, self.at, self.look)["no_room_for"][0]["symbol"], "MU")
            self.assertEqual(strategy.review(swap, self.now, self.at), {"sell": [], "swap": swap["swap"], "kept": 0})
            self.assertIn("fp swap", self.sell()["refused"][0])  # never one side alone
            go = lambda **q: strategy.swap(q, self.now, self.at, self.look, self.cfg)
            before = [f.read_bytes() for f in (self.at.paper, self.at.plans, self.at.journal)]
            with self.assertRaisesRegex(ValueError, "MU: no quote"):
                go(ORCL=QUOTE)
            with mock.patch.object(strategy, "MIN_PRICE", 500.0):  # the new one is refused, after the old one was sold
                got = go(ORCL=QUOTE, MU=QUOTE)
            self.assertEqual((got["by"], got["still_held"]), ("MU", "ORCL"))
            with mock.patch.object(strategy, "buy", side_effect=OSError("offline")), self.assertRaises(OSError):
                go(ORCL=QUOTE, MU=QUOTE)
            self.assertEqual(before, [f.read_bytes() for f in (self.at.paper, self.at.plans, self.at.journal)])
            self.assertEqual(list(self.held()), ["ORCL"])
            got = go(ORCL=QUOTE, MU=QUOTE)
            self.assertEqual((got["sold"], got["bought"]), ("ORCL", "MU"))
            self.assertTrue(got["why"].startswith("swapped for MU"))
            self.assertEqual(list(self.held()), ["MU"])
            with self.assertRaisesRegex(ValueError, "held already"):
                go(ORCL=QUOTE, MU=QUOTE)
        self.assertEqual({k for k in outcomes.followed(self.at) if "#" in k and "decided" not in k},
                         {"2026-12-15/ORCL#sold", "2026-12-15/MU#in"})


class SecondOpinion(Case):
    FABLE, OTHER = ["claude-fable-5-2"], ["claude-other-1"]

    def both(self, first="buy", second="pass", models=FABLE, sym="ORCL"):
        """Both answers on one read, each with the models it ran on; None leaves an answer or the models out."""
        rid = self.read(sym)
        strategy.facts(rid, self.now, self.at, self.look)
        for agent, verdict, ran in zip(strategy.AGENTS, (first, second), (models, self.OTHER)):
            if verdict:
                strategy.decide(self.decision(rid, verdict=verdict), self.now, self.at, agent)
            if ran:
                strategy.ran_on(agent, ran, self.now, self.at)
        return next((d for d in strategy.settle(self.now, self.at) if d["symbol"] == sym), None)

    def test_the_decider_counts_and_the_second_is_only_logged(self):
        d = self.both()
        self.assertEqual((d["verdict"], d["agent"], d["models"]), ("buy", "decider", self.FABLE))
        self.assertEqual((d["other"]["verdict"], d["other"]["models"]), ("pass", self.OTHER))
        self.assertNotIn("instead", d)
        self.assertIn("bought", self.buy())
        self.assertEqual(self.both("pass", "buy", sym="MU")["verdict"], "pass")
        self.assertIn("no decision", self.buy("MU")["refused"][0])

    def test_the_second_decides_when_fable_didnt(self):
        for sym, first, models, why in (("A", None, None, "gave no answer"), ("B", "buy", self.OTHER, "ran on claude-other-1"),
                                        ("C", "buy", self.FABLE + self.OTHER, "ran on claude-other-1")):
            d = self.both(first, "pass", models, sym)
            self.assertEqual((d["agent"], d["verdict"]), ("second-opinion", "pass"))
            self.assertIn(why, d["instead"])

    def test_one_answer_is_enough_and_none_never_fails(self):
        self.assertIsNone(self.both(None, None, None))
        d = self.both("buy", None, self.OTHER, "MU")
        self.assertEqual((d["agent"], d["verdict"], d["other"]), ("decider", "buy", None))
        self.assertIn("instead", d)
        self.assertEqual(self.both("buy", "pass", None, "CSCO")["models"], [])  # unknown: the decider still counts

    def test_nothing_is_bought_on_an_answer_alone_and_each_answers_once(self):
        rid = self.read()
        strategy.facts(rid, self.now, self.at, self.look)
        strategy.decide(self.decision(rid), self.now, self.at)
        self.assertIn("no decision", self.buy()["refused"][0])
        with self.assertRaisesRegex(ValueError, "already answered"):
            strategy.decide(self.decision(rid), self.now, self.at)

    def test_a_late_answer_doesnt_count_the_next_day(self):
        rid = self.read()
        strategy.facts(rid, self.now, self.at, self.look)
        strategy.decide(self.decision(rid), self.now, self.at)
        self.go(sessions.after(DAY, 1))
        self.assertEqual(strategy.settle(self.now, self.at), [])
        strategy.decide(self.decision(rid, verdict="pass"), self.now, self.at)
        self.assertEqual([d["verdict"] for d in strategy.settle(self.now, self.at)], ["pass"])

    def test_settle_still_lists_the_picks_when_its_run_again(self):
        self.both(sym="A")
        self.both(sym="B")
        for day, left in ((DAY, ["A", "B"]), (sessions.after(DAY, 1), ["B"]), (sessions.after(DAY, 2), [])):
            self.go(day)
            self.assertEqual([d["symbol"] for d in strategy.settle(self.now, self.at)], left)
            if day == DAY:
                self.buy("A")
        self.assertEqual(len(strategy.load("decisions", self.at)), 2)

    def test_facts_with_a_gap_are_looked_up_again(self):
        rid = self.read()
        works, self.look.daily = self.look.daily, mock.Mock(side_effect=ConnectionError)
        self.assertIn("missing", strategy.same_facts(rid, self.now, self.at, self.look))
        self.look.daily = works
        self.assertNotIn("missing", strategy.same_facts(rid, self.now, self.at, self.look))

    def test_both_see_the_same_facts(self):
        rid = self.read()
        first = strategy.same_facts(rid, self.now, self.at, self.look)
        self.look.bars = {"ORCL": bar(DAY, close=120.0)}
        self.assertEqual(strategy.same_facts(rid, self.now + timedelta(minutes=20), self.at, self.look), first)
        self.assertNotEqual(strategy.same_facts(rid, self.now + timedelta(hours=2), self.at, self.look), first)

    def test_the_hook_logs_the_models_and_never_the_error_text(self):
        f = self.at.logs / "agent.jsonl"
        self.at.logs.mkdir(parents=True, exist_ok=True)
        f.write_text("\n".join(json.dumps({"type": "assistant", "message": {"model": m}}) for m in
                               ("claude-fable-5-2", "<synthetic>", "claude-other-1")) + '\n{"type": "user", "message": {}}\n')
        failed = self.at.logs / "session" / "subagents" / "agent-a1.jsonl"  # where one that ended on an error leaves it
        failed.parent.mkdir(parents=True)
        shutil.copy(f, failed)
        both = ["claude-fable-5-2", "claude-other-1"]
        with mock.patch.object(strategy, "Places", lambda: self.at):
            for event, models in (({"agent_transcript_path": str(f)}, both),
                                  ({"transcript_path": str(self.at.logs / "session.jsonl"), "agent_id": "a1"}, both),
                                  ({"model": "claude-fable-5-2"}, [])):  # the model asked for proves nothing
                hook.ran({"agent_type": "decider", **event})
                self.assertEqual(strategy.load("answers", self.at)[-1]["models"], models)
            hook.ran({"agent_type": "Explore", "agent_transcript_path": str(f)})
            self.assertEqual(len(strategy.load("answers", self.at)), 3)
            hook.ran({"agent_type": "drift-second", "agent_transcript_path": str(f)})  # its old name
            self.assertEqual(strategy.load("answers", self.at)[-1]["agent"], "second-opinion")

    def test_the_summary_shows_where_they_agreed(self):
        self.both("buy", "pass", sym="A")
        self.both("buy", "buy", sym="B")
        self.both(None, "buy", None, "C")
        end = sessions.after(DAY, 20)
        self.look.bars = {"A": bar(end, adj=110.0)}
        self.go(sessions.after(DAY, 21))
        outcomes.run(self.now, self.at, self.look)
        s = outcomes.summary(self.at, self.look)
        self.assertEqual({k: (g["n"], g["vs_spy_pct"]) for k, g in s["second_opinion"].items()}, {
            "both_buy": (1, 0.0), "only_the_decider_buys": (1, 10.0), "only_the_second_buys": (0, None), "both_pass": (0, None)})
        self.assertEqual(s["decider"]["decisions_by_model"], {"claude-fable-5-2": 2, "claude-other-1": 1})


class OldName(Case):
    """Records written when the strategy was called drift."""

    def setUp(self):
        super().setUp()
        with mock.patch.object(strategy, "TAG", "[drift]"), mock.patch.object(strategy, "RENAMED", {}), \
                mock.patch.object(strategy, "AGENTS", ("drift-decider", "drift-second")):
            rid = self.read()
            strategy.facts(rid, self.now, self.at, self.look)
            for agent in strategy.AGENTS:
                strategy.decide(self.decision(rid), self.now, self.at, agent)
            strategy.ran_on("drift-decider", ["claude-fable-5-2"], self.now, self.at)
            strategy.settle(self.now, self.at)
            self.buy()

    def test_an_answer_still_belongs_to_its_agent(self):
        rid = f"{DAY}/ORCL"
        got = strategy._answers(rid, 0, self.now, self.at)
        self.assertEqual((set(got), got["decider"]["models"]), (set(strategy.AGENTS), ["claude-fable-5-2"]))
        self.assertEqual(outcomes.summary(self.at, self.look)["decider"]["decisions_by_model"], {"claude-fable-5-2": 1})

    def test_a_holding_keeps_its_stop_and_its_losses_count_against_the_setup(self):
        self.assertEqual(setupstop.entry_setups("ORCL", exits.load(self.at.plans)), ["fine-print"])
        self.look.bars = {"ORCL": bar(sessions.after(DAY, 1), low=70.0)}
        self.go(sessions.after(DAY, 1))
        self.assertEqual(self.exits()["did"][0]["price"], 75.0)
        journal = record.load(self.at.journal)
        self.assertEqual(record.summarize(journal)["by_tag"], [{"tag": "fine-print", "entered": 1, "closed": 1, "wins": 0, "pnl": -125.0}])
        self.assertEqual(setupstop.drawdown("fine-print", journal, 10_000, "2026-12-08")["drawdown_usd"], 125.0)


class YourStocks(Case):
    """The stocks the owner holds or just sold (mine.py) are never bought, and never keep the bot from selling."""

    def save(self, held=(), trades=()):
        t = self.now.isoformat()
        mine.save({"through": t, "list": {"as_of": t, "held": [{"symbol": s, "of": of} for s, of in held]}, "trades": list(trades)},
                  self.now, self.at.logs / mine.LOG.name)

    def test_the_finder_has_to_bring_others(self):
        self.save([("AAAL", "AAA")])
        rows = [{"symbol": s, "source": "sec", "why": "x"} for s in ("AAA", "BBB")]
        with self.assertRaisesRegex(ValueError, r"bring others: AAA \(you hold it \(AAAL\)\)$"):
            strategy.find({"candidates": rows}, self.now, self.at)
        self.assertEqual(strategy.find({"candidates": rows[1:], "left_out": rows[:1]}, self.now, self.at)["to_read"], ["BBB"])

    def test_a_pick_you_hold_is_refused_and_more_research_asked_for(self):
        self.save([("ORCL", None)])
        self.assertEqual(self.decide()[0]["cant_buy"], ["you hold it"])
        self.assertEqual(strategy.more_research(self.now, self.at)["can_be_bought"], [])
        self.assertEqual(self.buy()["refused"], ["you hold it"])
        self.assertNotIn("account", strategy.load("refused", self.at)[-1])  # so the next pick, or a weak one, still gets its turn

    def test_a_weak_pick_is_never_one_you_hold(self):
        self.save([("ORCL", None)])
        for sym, p in (("ORCL", 0.5), ("CSCO", 0.47)):
            self.decide(sym, verdict="pass", p_beats_spy=p)
        strategy.more_research(self.now, self.at)
        strategy.find({"candidates": []}, self.now, self.at, wider=True)
        self.assertEqual(strategy.best_left(self.now, self.at)["weak_pick"], "CSCO")

    def test_a_stock_the_bot_has_already_can_still_be_sold(self):
        self.decide()
        self.buy()
        self.save([("ORCL", None)])
        self.go(sessions.after(DAY, 1))
        self.assertEqual(self.exits()["held"][0]["symbol"], "ORCL")
        strategy.review({"holdings": [{"symbol": "ORCL", "verdict": "sell", "why": "x", "source": "https://y"}]}, self.now, self.at)
        self.assertEqual(strategy.sell("ORCL", QUOTE, self.now, self.at, self.look, self.cfg)["sold"], "ORCL")

    def test_a_losing_sale_starts_its_30_days_and_says_when_you_bought_just_before(self):
        self.decide()
        self.buy()
        self.save(trades=[{"id": "m1", "at": self.now.isoformat(), "side": "buy", "symbol": "ORCL", "of": None,
                           "account": "ira", "result": "unknown", "none_left": None}])
        hit = sessions.after(DAY, 1)
        self.look.bars["ORCL"] = bar(hit, low=70.0)
        self.go(sessions.after(DAY, 3))
        self.exits()
        [logged] = washlog.load(self.at.logs / washlog.LOG.name)
        self.assertEqual((logged["symbol"], logged["sold"], logged["note"]),
                         ("ORCL", hit.isoformat(), f"washed already: you bought it on {DAY}"))
        self.assertIn("the bot sold it at a loss", mine.why("ORCL", self.now.date(), self.at.logs))

    def test_a_gain_starts_nothing(self):
        self.decide()
        self.buy()
        self.look.price = 120.0
        self.go(sessions.after(DAY, 1))
        strategy.review({"holdings": [{"symbol": "ORCL", "verdict": "sell", "why": "x", "source": "https://y"}]}, self.now, self.at)
        strategy.sell("ORCL", (119.9, 120.0), self.now, self.at, self.look, self.cfg)
        self.assertEqual(washlog.load(self.at.logs / washlog.LOG.name), [])


class CommandLine(unittest.TestCase):
    def run_fp(self, *args, stdin="", **patches):
        with mock.patch("sys.argv", ["fp", *args]), mock.patch("sys.stdin", io.StringIO(stdin)), \
                mock.patch("fineprint._writes_paper"), mock.patch.object(guardrails, "load", template_guardrails), \
                mock.patch.multiple(strategy, **patches), contextlib.redirect_stdout(io.StringIO()) as printed:
            fineprint.main()
        return json.loads(printed.getvalue())

    def test_passes_the_agents_answer_and_the_recorded_quotes_on(self):
        recorded = mock.patch.object(paper, "quotes", lambda now, typed: {"ORCL": (1.0, 2.0)})
        recorded.start()
        self.addCleanup(recorded.stop)
        self.assertEqual(self.run_fp("find", stdin='{"candidates": []}', find=lambda form, now, wider: [form, wider]),
                         [{"candidates": []}, False])
        self.assertEqual(self.run_fp("find", "--wider", stdin='{"candidates": []}', find=lambda form, now, wider: wider), True)
        self.assertEqual(self.run_fp("find", "--seen", seen=lambda now: "seen"), "seen")
        self.assertEqual(self.run_fp("decide", stdin='[{"symbol": "A"}]', decide_all=lambda forms, now, agent: [
            {**f, "verdict": "buy", "p_beats_spy": 0.6} for f in forms])[0]["symbol"], "A")
        buy = lambda s, q, now: [s, q]
        self.assertEqual(self.run_fp("buy", "orcl", buy=buy), ["ORCL", [1.0, 2.0]])
        self.assertEqual(self.run_fp("buy", "MU", buy=buy), ["MU", None])
        self.assertEqual(self.run_fp("exits", run_exits=lambda q, now: q), {})  # the reviewer answers first
        self.assertEqual(self.run_fp("exits", "--sell", run_exits=lambda q, now: q), {"ORCL": [1.0, 2.0]})
        self.assertEqual(self.run_fp("swap", swap=lambda q, now: q), {"ORCL": [1.0, 2.0]})
        self.assertEqual(self.run_fp("sell", "MU", "--price", "31.5", sell=lambda s, q, now, price: [s, q, price]), ["MU", None, 31.5])

    def test_settle_says_whats_missing_and_final_names_the_weak_pick(self):
        row = {"date": "2026-12-08", "symbol": "A", "verdict": "pass", "p_beats_spy": 0.5, "why": "x", "agent": "decider", "models": []}
        weak = {**row, "verdict": "buy", "weak": True}
        got = self.run_fp("settle", settle=lambda now: [{**row, "case_against": "y"}], more_research=lambda now: {"wanted": 2}, best_left=None)
        self.assertEqual(got, {"decisions": [{**row, "instead": None}], "more_research": {"wanted": 2}})
        answers = iter([[row], [weak]])
        got = self.run_fp("settle", "--final", settle=lambda now: next(answers), best_left=lambda now: {"weak_pick": "A", "why": "z"}, more_research=None)
        self.assertEqual(got, {"decisions": [{**weak, "instead": None}], "weak_pick": "A", "why": "z"})

    def test_a_session_from_before_the_rename_can_still_sell(self):
        with mock.patch.object(paper, "quotes", lambda now, typed: {"A": (1.0, 2.0)}):
            self.assertEqual(self.run_fp("drift", "exits", "--quote", "A=1,2", run_exits=lambda q, now: q), {"A": [1.0, 2.0]})
            self.assertEqual(self.run_fp("drift", "sell", "A", "--quote", "A=1,2", sell=lambda s, q, now, price: s), "A")
        self.assertEqual(self.run_fp("drift", "reviewed", stdin="{}", review=lambda form, now: form), {})

    def test_the_old_name_opens_only_the_steps(self):
        for args in (("peak", "reset"), ("graveyard", "revive", "fine-print", "--reason", "x"), ("init",), ()):
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()) as said:
                self.run_fp("drift", *args, settle=None)
            self.assertIn("invalid choice: 'drift'", said.getvalue())


class Outcomes(Case):
    def test_the_summary_splits_the_buys_and_counts_only_the_current_rules(self):
        self.decide("A")  # judged first, bought
        self.buy("A")
        self.decide("B")  # judged first, never bought
        with mock.patch.object(strategy, "_version", lambda: {"rules": "older"}):
            self.decide("OLD")
        strategy._research("asked", self.now, self.at)
        self.decide("C")  # judged after more research was asked for
        self.assertEqual([d["symbol"] for d in strategy.load("decisions", self.at) if d.get("second_look")], ["C"])
        old = reads.path_for(f"{DAY}/OLD", self.at.reads)
        old.write_text(json.dumps({k: v for k, v in json.loads(old.read_text()).items() if k != "rules"}))  # as before Dec 26
        self.look.bars = {"C": bar(sessions.after(DAY, 20), adj=105.0)}
        self.go(sessions.after(DAY, 21))
        outcomes.run(self.now, self.at, self.look)
        s = outcomes.summary(self.at, self.look)
        d = s["decider"]
        self.assertEqual([d[k]["n"] for k in ("buys", "bought", "second_look")], [3, 1, 1])
        self.assertEqual((d["second_look"]["vs_spy_pct"], d["under_earlier_rules"], s["reader"]["materiality 4"]["n"]), (5.0, 1, 3))
        everything = outcomes.summary(self.at, self.look, every=True)
        self.assertEqual((everything["decider"]["buys"]["n"], everything["reader"]["materiality 4"]["n"]), (4, 4))
        self.assertEqual(s["still_running"], everything["still_running"])

    def test_follows_every_stock_for_5_and_20_sessions_less_spy(self):
        strategy.find({"left_out": [{"symbol": "MU", "source": "scan", "why": "no news"}]}, self.now, self.at)
        self.read()
        self.assertEqual(outcomes.run(self.now, self.at, self.look), {"logged": 0})
        end = sessions.after(DAY, 20)
        self.look.bars = {"MU": bar(end, adj=110.0), "SPY": bar(end, adj=102.0)}
        self.go(sessions.after(DAY, 21))
        self.assertEqual(outcomes.run(self.now, self.at, self.look)["logged"], 4)
        self.assertEqual(outcomes.run(self.now, self.at, self.look)["logged"], 0)
        got = {(r["id"][11:], r["sessions"]): r["vs_spy_pct"] for r in strategy.load("followed", self.at)}
        self.assertEqual(got, {("MU", 5): 0.0, ("MU", 20): 8.0, ("ORCL", 5): 0.0, ("ORCL", 20): -2.0})

    def test_a_decision_is_scored_from_the_day_it_was_made(self):
        rid = self.read()
        d1, end = sessions.after(DAY, 1), sessions.after(DAY, 21)
        self.look.bars = {"ORCL": {d: {**b, "adj": 110.0} for d, b in flat(d1, end).items()}}
        self.go(d1)
        strategy.facts(rid, self.now, self.at, self.look)
        strategy.decide(self.decision(rid), self.now, self.at)
        strategy.settle(self.now, self.at)
        self.go(sessions.after(end, 1))
        outcomes.run(self.now, self.at, self.look)
        got = {r["id"]: r["vs_spy_pct"] for r in strategy.load("followed", self.at) if r["sessions"] == 20}
        self.assertEqual(got, {rid: 10.0, rid + "#decided": 0.0})

    def test_waits_for_a_missing_price_then_takes_the_last_one(self):
        self.read()
        self.look.daily = lambda sym, first: flat(first, self.now.date() if sym == "SPY" else DAY)
        self.go(sessions.after(DAY, 6))
        self.assertEqual(outcomes.run(self.now, self.at, self.look), {"logged": 0, "price_lookup_failed": ["ORCL"]})
        self.go(sessions.after(DAY, 11))
        self.assertEqual(outcomes.run(self.now, self.at, self.look)["logged"], 1)

    def test_a_stopped_out_trade_is_compared_with_a_fixed_stop_and_just_holding(self):
        self.decide()
        self.buy()
        d = [sessions.after(DAY, n) for n in range(21)]
        self.look.bars = {"ORCL": {**bar(d[1], close=130.0), **bar(d[2], open=120.0, low=108.0, close=108.0), **bar(d[20], close=140.0)}}
        self.go(d[1], "16:10")
        self.exits()
        self.go(d[2], "16:10")
        self.exits()
        self.assertEqual(outcomes.trades(self.now, self.at, self.look), {"logged": 0})
        self.go(d[20], "16:10")
        for logged in (1, 0):
            self.assertEqual(outcomes.trades(self.now, self.at, self.look), {"logged": logged})
        row = strategy.load("trades", self.at)[0]
        self.assertEqual((row["pct"], row["fixed_stop_pct"], row["just_held_pct"], row["sessions"]), (10.5, 40.0, 40.0, 2))
        self.assertEqual(outcomes.summary(self.at, self.look)["exits"]["stopped_out"]["n"], 1)

    def test_the_old_rule(self):
        self.assertTrue(outcomes.old_rule(form(materiality=3)))
        for kw in ({"materiality": 2}, {"gap_fits_news": "over"}, {"catalyst_type": "analyst"}, {"gap_pct": 3.0},
                   {"red_flags": ["dilution"]}, {"catalyst_type": "contract"}, {"catalyst_type": "earnings"},
                   {"challenge": {"verdict": "broken", "notes": "old"}}):
            self.assertFalse(outcomes.old_rule(form(**kw)), kw)
        self.assertTrue(outcomes.old_rule(form(gap_pct=2.5, market_cap_b=40)))
        new = form()  # code measures these two now
        del new["gap_pct"]
        for gap, cap, ok in ((2.5, 40e9, True), (2.5, 1e9, False), (4.5, None, True), (None, 40e9, False)):
            self.assertEqual(outcomes.old_rule(new, {"price": {"since_the_news_pct": gap}, "company": {"marketCap": cap}}), ok, (gap, cap))
        self.assertFalse(outcomes.old_rule(new))

    def test_the_verdict_waits_for_enough_weeks_and_then_can_pass_or_fail(self):
        def rows(edge):
            return [((DAY + timedelta(weeks=i % 15)).isoformat(), i % 2 == 0, (edge if i % 2 == 0 else 0) + (i % 7 - 3))
                    for i in range(200)]
        self.assertEqual(outcomes._verdict(outcomes._group(rows(5)), 15), "the picks add something")
        self.assertIn("too early", outcomes._verdict(outcomes._group(rows(5)), 5))
        self.assertEqual(outcomes._verdict(outcomes._group(rows(0)), 15), "no difference shown")
        self.assertEqual(outcomes._verdict(outcomes._group(rows(-5)), 15), "worse than what it passed on")

    def test_summary_with_nothing_and_with_a_finished_buy(self):
        self.assertEqual(outcomes.summary(self.at, self.look)["account"], {"days": 0})
        self.decide()
        for i in range(25):
            self.go(sessions.after(DAY, i), "16:30")
            strategy._append("account", [{"date": self.now.date().isoformat(), "value": 10_000 + i, "cash": 0, "open": 1}], self.at)
        outcomes.run(self.now, self.at, self.look)
        s = outcomes.summary(self.at, self.look)
        self.assertEqual((s["decider"]["buys"]["n"], s["reader"]["old fixed rule"]["n"]), (1, 1))
        self.assertIn("too early: 1 of 60", s["decider"]["verdict"])
        self.assertEqual((s["account"]["days"], s["account"]["return_pct"], s["account"]["spy_pct"]), (25, 0.24, 0.0))


if __name__ == "__main__":
    unittest.main()
