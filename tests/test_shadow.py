import json
import shutil
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from fineprint import quant, shadow
from tests.test_reads import form

ET = ZoneInfo("America/New_York")
DAY = date(2026, 12, 21)


def minutes(start, end, o, high, low, close, day=DAY):
    """One 1-minute bar per minute from start up to (not including) end."""
    t, stop, out = datetime.strptime(start, "%H:%M"), datetime.strptime(end, "%H:%M"), []
    while t < stop:
        out.append({"start": datetime(day.year, day.month, day.day, t.hour, t.minute, tzinfo=ET), "open": o,
                    "high": high, "low": low, "close": close, "volume": 1000.0})
        t += timedelta(minutes=1)
    return out


# Opens at 10.00; the 9:30-9:35 range is 9.90-10.20, so the risk is 0.30: stop 9.70, target 10.60, and the real
# breakout trigger is 10.21.
RANGE = minutes("09:30", "09:35", 10.0, 10.2, 9.9, 10.1)
QUIET = minutes("09:35", "15:50", 10.1, 10.15, 10.0, 10.1)  # no breakout, no stop, no target
AFTER = minutes("15:50", "16:00", 10.1, 12.0, 8.0, 10.1)    # after the exit time: ignored


class Simulate(unittest.TestCase):
    def test_flat_day_exits_at_1550_with_no_breakout(self):
        r = shadow.simulate(RANGE + QUIET + AFTER)
        self.assertEqual((r["status"], r["entry"], r["entry_time"], r["exit_time"], r["breakout"]),
                         ("time", 10.0, "09:30", "15:49", False))
        self.assertAlmostEqual(r["stop"], 9.7)
        self.assertAlmostEqual(r["target"], 10.6)
        self.assertAlmostEqual(r["r"], round(0.1 / 0.3, 2))
        self.assertLess(r["r_slip"], r["r"])

    def test_target_touch(self):
        bars = RANGE + minutes("09:35", "10:00", 10.3, 10.65, 10.25, 10.5) + QUIET[25:] + AFTER
        r = shadow.simulate(bars)
        self.assertEqual((r["status"], r["exit"], r["exit_time"], r["r"], r["breakout"]),
                         ("target", 10.6, "09:35", 2.0, True))

    def test_stop_wins_a_bar_that_touches_both(self):
        bars = RANGE + minutes("09:35", "09:36", 10.0, 10.7, 9.6, 10.0) + QUIET[1:] + AFTER
        r = shadow.simulate(bars)
        self.assertEqual((r["status"], r["exit"], r["r"]), ("stop", 9.7, -1.0))

    def test_gap_below_the_stop_exits_at_its_open(self):
        bars = RANGE + minutes("09:35", "16:00", 9.5, 9.6, 9.4, 9.5)
        r = shadow.simulate(bars)
        self.assertEqual((r["status"], r["exit"]), ("stop", 9.5))
        self.assertAlmostEqual(r["r"], round(-0.5 / 0.3, 2))

    def test_the_stop_cant_fire_inside_the_range(self):
        # the range's own low is 9.90, above the 9.70 stop, so a trade is always on after 9:35
        r = shadow.simulate(RANGE + QUIET + AFTER)
        self.assertGreater(r["range_low"], r["stop"])

    def test_bars_without_an_open_use_the_first_close(self):
        bars = [{k: v for k, v in b.items() if k != "open"} for b in RANGE + QUIET + AFTER]
        r = shadow.simulate(bars)
        self.assertEqual((r["entry"], r["status"]), (10.1, "time"))

    def test_not_over_yet_or_no_bars(self):
        self.assertEqual(shadow.simulate(RANGE + QUIET[:60])["status"], "incomplete")
        self.assertEqual(shadow.simulate(RANGE[:3])["status"], "incomplete")
        self.assertEqual(shadow.simulate([])["status"], "no_data")

    def test_a_range_with_no_width(self):
        bars = minutes("09:30", "09:35", 10.0, 10.0, 10.0, 10.0) + QUIET + AFTER
        self.assertEqual(shadow.simulate(bars)["status"], "no_range")


class Rank(unittest.TestCase):
    def test_gate_passers_first_then_scores(self):
        rs = [{**form(ticker="LOW", materiality=2), "id": "d/LOW"},
              {**form(ticker="OVER", materiality=5, gap_fits_news="over"), "id": "d/OVER"},
              {**form(ticker="PASS", materiality=4), "id": "d/PASS"},
              {**form(ticker="UNDER", materiality=5, gap_fits_news="under", confidence=0.4), "id": "d/UNDER"}]
        self.assertEqual([r["ticker"] for r in shadow.rank(rs)], ["PASS", "UNDER", "OVER", "LOW"])

    def test_rejected_by_names_the_failed_checks_and_the_option(self):
        read = {**form(ticker="X", materiality=2, challenge={"verdict": "broken", "notes": "old news"}), "id": "d/X"}
        self.assertEqual(shadow.rejected_by(read), ["materiality", "challenge"])
        ok = {**form(ticker="Y", materiality=4), "id": "d/Y"}
        self.assertEqual(shadow.rejected_by(ok), [])
        self.assertEqual(shadow.rejected_by(ok, [{"id": "d/Y", "choice": "none", "reason": "liquidity"}]), ["option"])


class Run(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.reads, self.log = self.dir / "reads", self.dir / "logs" / "shadow.jsonl"
        self.fetched = []

    def save(self, day, sym, **kw):
        p = self.reads / day.isoformat() / f"{sym}.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({**form(ticker=sym, **kw), "id": f"{day}/{sym}"}))

    def fetch(self, symbol, day):
        self.fetched.append(symbol)
        if symbol == "LATE":
            return RANGE + QUIET[:30]  # the day isn't over
        return RANGE + QUIET + AFTER

    def run_it(self, picks=shadow.PICKS):
        return shadow.run(DAY.isoformat(), DAY.isoformat(), fetch=self.fetch, log=self.log, root=self.reads,
                          option_rows=[], picks=picks)

    def test_five_picks_a_day_whatever_the_gate_said(self):
        self.save(DAY, "AAA", materiality=4)
        for i, sym in enumerate(("BBB", "CCC", "DDD", "EEE", "FFF")):
            self.save(DAY, sym, materiality=3 - i % 3)
        out = self.run_it()
        self.assertEqual(out["days"], [{"date": DAY.isoformat(), "reads": 6, "picks": 5, "short": 0}])
        self.assertEqual(len(out["rows"]), 5)
        first = out["rows"][0]
        self.assertEqual((first["symbol"], first["pick"], first["passed"], first["rejected_by"]),
                         ("AAA", 1, True, []))
        self.assertTrue(all(not r["passed"] and "materiality" in r["rejected_by"] for r in out["rows"][1:]))
        self.assertEqual(out["logged"], 5)

    def test_a_short_day_takes_what_it_has_and_says_so(self):
        self.save(DAY, "AAA", materiality=4)
        self.save(DAY, "BBB", materiality=2)
        out = self.run_it()
        self.assertEqual(out["days"][0]["short"], 3)
        self.assertEqual(len(out["rows"]), 2)

    def test_each_once_and_unfinished_days_wait(self):
        self.save(DAY, "AAA", materiality=4)
        self.save(DAY, "LATE", materiality=4)
        first = self.run_it()
        self.assertEqual({r["symbol"]: r["status"] for r in first["rows"]}, {"AAA": "time", "LATE": "incomplete"})
        self.assertEqual(first["logged"], 1)
        self.fetched.clear()
        second = self.run_it()
        self.assertEqual((second["logged"], self.fetched), (0, ["LATE"]))
        self.assertEqual(len(shadow.load(self.log)), 1)

    def test_summary_splits_passed_and_rejected(self):
        self.save(DAY, "AAA", materiality=4)
        self.save(DAY, "BBB", materiality=2)
        out = self.run_it()
        s = out["summary"]
        self.assertEqual((s["days"], s["all"]["trades"]), (1, 2))
        self.assertEqual(set(s["by_gate"]), {"passed", "rejected"})
        self.assertEqual(s["by_rejection"]["materiality"]["trades"], 1)
        self.assertEqual(s["by_breakout"]["no breakout"]["trades"], 2)


class Quant(unittest.TestCase):
    def test_shadow_section_is_apart_from_the_setups(self):
        rows = [{"date": "2026-12-21", "status": "time", "r": 0.5, "r_slip": 0.4, "passed": i % 2 == 0,
                 "rejected_by": [] if i % 2 == 0 else ["materiality"], "breakout": False, "pick": i % 5 + 1}
                for i in range(6)]
        rep = quant.report([], [], {"shadow": 6}, 10_000, 30.0, runs=50, shadow_trades=shadow.summary(rows))
        self.assertEqual(rep["setups"][0]["trades"], 0)
        groups = {g["group"]: g for g in rep["shadow_trades"]["groups"]}
        self.assertEqual((groups["all"]["trades"], groups["passed"]["trades"], groups["rejected"]["trades"]),
                         (6, 3, 3))
        self.assertTrue(groups["all"]["verdict"].startswith("too few"))
        self.assertIn("shadow", rep["ideas_tested"]["names"])
        self.assertIn("Shadow trades", quant.render(rep))

    def test_no_shadow_log_no_section(self):
        rep = quant.report([], [], {}, 10_000, 30.0, runs=50)
        self.assertNotIn("shadow_trades", rep)


if __name__ == "__main__":
    unittest.main()
