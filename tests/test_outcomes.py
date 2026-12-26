"""Tests for what every read's stock did next (outcomes.py)."""

import json
import shutil
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from zoneinfo import ZoneInfo

import pandas as pd

import fineprint
from fineprint import gate, market, outcomes, reads

from tests.test_books import weekdays
from tests.test_reads import form

ET = ZoneInfo("America/New_York")
DAYS = weekdays(date(2026, 9, 1), 60)


def bars(*rows, day=DAYS[0]):
    """1-minute bars from (hhmm, open, high, low, close)."""
    return [{"start": datetime.fromisoformat(f"{day}T{t}").replace(tzinfo=ET), "open": o, "high": h, "low": lo,
             "close": c} for t, o, h, lo, c in rows]


OPENING = ("09:30", 10.0, 10.5, 9.5, 10.2)  # trigger 10.51, limit 10.61, stop 9.5, target 12.53


class Breakout(unittest.TestCase):
    def test_target(self):
        r = outcomes.breakout(bars(OPENING, ("09:40", 10.3, 10.6, 10.2, 10.55), ("11:00", 11, 13, 11, 12.9)))
        self.assertEqual((r["status"], r["entry"], r["exit"], r["r"]), ("target", 10.51, 12.53, 2.0))
        self.assertLess(r["r_net"], 2.0)

    def test_a_bar_that_touches_both_counts_as_the_stop(self):
        r = outcomes.breakout(bars(OPENING, ("09:40", 10.3, 13, 9.4, 10)))
        self.assertEqual((r["status"], r["r"]), ("stop", -1.0))

    def test_stop_moves_to_the_entry_after_one_r(self):
        r = outcomes.breakout(bars(OPENING, ("09:40", 10.3, 10.6, 10.2, 10.55), ("10:00", 10.6, 11.6, 10.6, 11.5),
                                   ("10:05", 11.0, 11.0, 10.0, 10.1)))
        self.assertEqual((r["status"], r["r"]), ("stop", 0.0))

    def test_out_by_the_same_day_exit(self):
        r = outcomes.breakout(bars(OPENING, ("09:40", 10.3, 10.6, 10.2, 10.55), ("15:49", 11, 11, 11, 11.0),
                                   ("15:55", 13, 13, 13, 13.0)))
        self.assertEqual((r["status"], r["exit"]), ("time", 11.0))

    def test_no_entry(self):
        past_limit = bars(OPENING, ("09:40", 10.9, 11, 10.8, 11))
        late = bars(OPENING, ("10:29", 10, 10.4, 10, 10), ("10:30", 10, 11, 10, 11))
        flat = bars(("09:30", 10, 10, 10, 10))
        self.assertEqual([outcomes.breakout(b)["status"] for b in (past_limit, late, bars(OPENING), flat, [])],
                         ["missed", "no_trigger", "no_trigger", "no_range", "no_data"])

    def test_bars_without_an_open(self):
        b = bars(OPENING, ("09:40", 0, 10.6, 10.2, 10.55), ("11:00", 0, 13, 11, 12.9))
        for x in b:
            del x["open"]
        self.assertEqual(outcomes.breakout(b)["r"], 2.0)


class Returns(unittest.TestCase):
    spy = {d: {"open": 100.0, "close": 101.0} for d in DAYS[:6]}

    def test_from_the_open_less_spy(self):
        px = {d: {"open": 50.0, "close": 50.0 + i} for i, d in enumerate(DAYS[:6])}
        self.assertEqual(outcomes.returns(DAYS[0], px, self.spy), {"day0": -1.0, "day1": 1.0, "day5": 9.0})

    def test_a_stock_that_stopped_trading_keeps_its_last_close(self):
        px = {DAYS[0]: {"open": 50.0, "close": 55.0}}
        self.assertEqual(outcomes.returns(DAYS[0], px, self.spy),
                         {"day0": 9.0, "day1": 9.0, "day5": 9.0, "last_price": DAYS[0]})
        self.assertIsNone(outcomes.returns(DAYS[1], px, self.spy))


class Run(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.log = self.dir / "outcomes.jsonl"
        for i, sym in ((0, "AAA"), (4, "BBB")):
            reads.save(form(ticker=sym), date.fromisoformat(DAYS[i]), root=self.dir / "reads")
        self.px = {d: {"open": 10.0, "close": 11.0} for d in DAYS}

    def run_at(self, i, hhmm="16:30", **kw):
        now = datetime.fromisoformat(f"{DAYS[i]}T{hhmm}").replace(tzinfo=ET)
        return outcomes.run(now=now, **{"daily": lambda s, first: self.px, "minutes": lambda s, d: bars(OPENING),
                                        "log": self.log, "root": self.dir / "reads", **kw})

    def test_waits_for_the_fifth_close_and_logs_once(self):
        self.assertEqual(self.run_at(5, "15:00"), {"logged": 0, "waiting": 2, "no_price": []})
        self.assertEqual(self.run_at(5), {"logged": 1, "waiting": 1, "no_price": []})
        self.assertEqual(self.run_at(9)["logged"], 1)
        self.assertEqual(self.run_at(9), {"logged": 0, "waiting": 0, "no_price": []})
        self.assertEqual([r["id"] for r in outcomes.load(self.log)], [f"{DAYS[0]}/AAA", f"{DAYS[4]}/BBB"])

    def test_missing_minute_bars_are_retried_then_logged_without_the_breakout(self):
        none = {"minutes": lambda s, d: []}
        self.assertEqual(self.run_at(5, **none)["waiting"], 2)
        self.assertEqual(self.run_at(40, **none)["logged"], 2)
        self.assertEqual(outcomes.load(self.log)[0]["breakout"], {"status": "no_data"})

    def test_a_dead_feed_logs_nothing(self):
        def down(*a):
            raise OSError
        self.assertIn("try again later", self.run_at(5, daily=down)["note"])
        self.assertEqual(self.run_at(9, daily=lambda s, first: self.px if s == "SPY" else {})["no_price"],
                         [f"{DAYS[0]}/AAA", f"{DAYS[4]}/BBB"])
        self.assertEqual(outcomes.load(self.log), [])


class Summary(unittest.TestCase):
    def sample(self, edge: float, days=DAYS[:30]):
        """8 reads a day, 2 of them passing the drift rule and beating the rest by `edge` on day5."""
        rows, rs = [], []
        for i, d in enumerate(days):
            for k in range(8):
                good = k < 2
                rid = f"{d}/S{k}"
                rs.append({**form(ticker=f"S{k}", materiality=3 if good else 1, expected_move_pct=1.0), "id": rid,
                           "trend": {"atr_pct": 4.0}})
                v = (i % 3 - 1) + (k % 2) + (edge if good else 0)
                rows.append({"id": rid, "date": d, "symbol": f"S{k}", "ret": {"day0": v, "day1": v, "day5": v},
                             "breakout": {"status": "time", "r": 1.0, "r_net": 0.5} if good else {"status": "missed"}})
        return rows, rs

    def primary(self, edge, **kw):
        return outcomes.summary(*self.sample(edge, **kw), runs=300)["primary"]["every_read"]

    def test_verdicts(self):
        self.assertEqual(self.primary(4.0)["verdict"], "the reads add something")
        self.assertEqual(self.primary(0.0)["verdict"], "no difference shown")
        self.assertEqual(self.primary(-4.0)["verdict"], "worse than the gappers it turned down")
        self.assertIn("too few", self.primary(4.0, days=DAYS[:19])["verdict"])
        self.assertAlmostEqual(self.primary(4.0)["vs_rest"]["diff"], 4.0)

    def test_better_than_the_rest_but_still_losing(self):
        rows, rs = self.sample(4.0)
        for r in rows:
            r["ret"]["day5"] -= 10
        self.assertIn("not after costs", outcomes.summary(rows, rs, 300)["primary"]["every_read"]["verdict"])

    def test_the_clean_sample_starts_after_the_rule_was_written(self):
        s = outcomes.summary(*self.sample(4.0), runs=50)["primary"][f"since_{outcomes.CLEAN_SINCE}"]
        self.assertEqual((s["reads"], s["vs_rest"]), (0, None))
        self.assertIn("too few", s["verdict"])

    def test_tables(self):
        s = outcomes.summary(*self.sample(1.0), runs=50)
        self.assertEqual(s["returns_less_spy"]["day5"]["every gapper"]["n"], 240)
        self.assertEqual(s["breakout_replay"]["passes the drift rule"],
                         {"reads": 60, "filled": 60, "wins": 60, "total_r_net": 30.0})
        self.assertEqual(s["breakout_replay"]["passes the gate"]["reads"], 0)
        # ATR 4% is a normal day of 2.5%; the good reads' gap is `under` (1.5 days), the rest are `under` but minor (1)
        rule = s["expected_move"]["rule"]
        self.assertEqual((rule["reads"], rule["mean_expected_pct"]), (240, 2.81))
        self.assertEqual(s["expected_move"]["rule, passes the gate"], {"reads": 0})
        self.assertEqual(s["expected_move"]["claude's guess (until moves.py)"]["mean_expected_pct"], 1.0)
        self.assertIsNone(s["breakout_r"]["passes the drift rule"]["vs_rest"])  # nothing else filled
        json.dumps(s)

    def test_a_move_set_too_high_shows(self):
        fair = outcomes._moves([(2.0, 1.6), (2.0, -1.6)])
        self.assertEqual((fair["actual_over_expected"], fair["reached"]), (outcomes.FAIR_RATIO, 0))
        self.assertEqual(outcomes._moves([(4.0, 1.6), (4.0, -1.6)])["actual_over_expected"], 0.4)
        self.assertEqual(outcomes._moves([(1.0, 1.6), (1.0, -1.6)])["reached"], 1)

    def test_an_older_read_gets_its_atr_looked_up(self):
        rows, rs = self.sample(1.0, days=DAYS[:2])
        for r in rs:
            del r["trend"]
        rs[0]["catalyst_type"] = "none_found"
        with mock.patch.object(outcomes, "load", return_value=rows), \
                mock.patch.object(reads, "all_reads", return_value=rs), \
                mock.patch.object(market, "trend", return_value={"atr_pct": 4.0}) as looked, \
                mock.patch.object(fineprint, "out") as out:
            fineprint.cmd_outcomes(SimpleNamespace(summary=True, since=None))
        self.assertEqual(looked.call_count, 15)  # not for a read with no news
        self.assertEqual(looked.call_args_list[0].args, ("S1", date.fromisoformat(DAYS[0])))
        self.assertEqual(out.call_args.args[0]["expected_move"]["rule"]["reads"], 15)

    def test_a_tiny_group_gets_no_interval(self):
        s = outcomes.summary(*self.sample(1.0, days=DAYS[:4]), runs=50)["returns_less_spy"]["day5"]
        self.assertEqual((s["passes the drift rule"]["n"], s["passes the drift rule"]["vs_rest"]), (8, None))
        self.assertIsNotNone(s["materiality 1"]["vs_rest"])

    def test_empty(self):
        self.assertEqual(outcomes.summary([], [])["reads"], 0)

    def test_groups(self):
        g = outcomes.groups(form())
        self.assertTrue({"passes the gate", "passes the drift rule", "materiality 4-5", "gap under"} <= g)
        self.assertIn("dilution or going concern", outcomes.groups(form(red_flags=["dilution"])))
        self.assertIn("no news found", outcomes.groups(form(catalyst_type="none_found")))


class Stored(unittest.TestCase):
    def test_a_read_keeps_the_rules_in_force(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(reads.save(form(rules="mine"), date(2026, 12, 28), root=Path(d))["rules"], gate.RULES)

    def test_daily_prices(self):
        idx = pd.DatetimeIndex([datetime(2026, 12, 23, tzinfo=ET), datetime(2026, 12, 24, tzinfo=ET)])
        h = pd.DataFrame({"Open": [1.0, float("nan")], "Close": [2.0, 3.0]}, index=idx)
        with mock.patch.object(market.yf, "Ticker", return_value=SimpleNamespace(history=lambda **k: h)):
            self.assertEqual(market.daily_prices("SPY", date(2026, 12, 1)), {"2026-12-23": {"open": 1.0, "close": 2.0}})
        with mock.patch.object(market.yf, "Ticker", return_value=SimpleNamespace(history=lambda **k: h[:0])):
            self.assertEqual(market.daily_prices("SPY", date(2026, 12, 1)), {})


if __name__ == "__main__":
    unittest.main()
