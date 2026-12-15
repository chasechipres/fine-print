import json
import shutil
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from fineprint import vwapentry
from tests.test_reads import form

ET = ZoneInfo("America/New_York")
DAY = date(2026, 12, 9)


def minutes(start, end, o, high, low, close, volume=1000.0):
    """One 1-minute bar per minute from start up to (not including) end."""
    t, stop, out = datetime.strptime(start, "%H:%M"), datetime.strptime(end, "%H:%M"), []
    while t < stop:
        out.append({"start": datetime(DAY.year, DAY.month, DAY.day, t.hour, t.minute, tzinfo=ET), "open": o,
                    "high": high, "low": low, "close": close, "volume": volume})
        t += timedelta(minutes=1)
    return out


# Range 9:30-9:35: high 10.00, low 9.80, so the 9:30 trigger is 10.01. The stock then sinks to a 9.20 low by
# 10:00 (closes below VWAP), and the 10:10 5-minute bar closes back above VWAP at 9.90. Entry: the 10:15 bar's
# open, 9.90; stop: the day's low so far, 9.20; risk 0.70; the 2R target is 11.30.
MORNING = (minutes("09:30", "09:35", 9.9, 10.0, 9.8, 9.9) + minutes("09:35", "10:00", 9.5, 9.6, 9.3, 9.4)
           + minutes("10:00", "10:10", 9.3, 9.4, 9.2, 9.3) + minutes("10:10", "10:15", 9.6, 9.95, 9.6, 9.9))
LATER = minutes("10:15", "10:30", 9.9, 9.98, 9.85, 9.95)  # stays under the 10.01 trigger before 10:30


class Simulate(unittest.TestCase):
    def test_reclaim_runs_to_target(self):
        bars = MORNING + LATER + minutes("10:30", "11:00", 10.5, 11.0, 10.4, 10.9) \
            + minutes("11:00", "16:00", 11.2, 11.4, 11.1, 11.3)
        r = vwapentry.simulate(bars)
        self.assertEqual((r["status"], r["signal_time"], r["entry_time"], r["entry"], r["stop"]),
                         ("target", "10:10", "10:15", 9.9, 9.2))
        self.assertAlmostEqual(r["target"], 11.3)
        self.assertEqual((r["exit"], r["exit_time"], r["r"]), (11.3, "11:00", 2.0))
        self.assertLess(r["r_slip"], r["r"])

    def test_stop_at_the_days_low(self):
        bars = MORNING + LATER + minutes("10:30", "10:35", 9.5, 9.6, 9.1, 9.2) \
            + minutes("10:35", "16:00", 9.5, 12.0, 9.4, 11.9)  # recovers afterwards, too late
        r = vwapentry.simulate(bars)
        self.assertEqual((r["status"], r["exit"], r["exit_time"], r["r"]), ("stop", 9.2, "10:30", -1.0))

    def test_gap_below_the_stop_exits_at_the_open(self):
        bars = MORNING + LATER + minutes("10:30", "16:00", 9.0, 9.1, 8.9, 9.0)
        r = vwapentry.simulate(bars)
        self.assertEqual((r["status"], r["exit"]), ("stop", 9.0))

    def test_flat_by_1550(self):
        bars = MORNING + LATER + minutes("10:30", "15:50", 10.0, 10.2, 9.9, 10.1) \
            + minutes("15:50", "16:00", 9.0, 12.0, 8.0, 11.9)  # after the exit time: ignored
        r = vwapentry.simulate(bars)
        self.assertEqual((r["status"], r["exit"], r["exit_time"]), ("time", 10.1, "15:45"))
        self.assertAlmostEqual(r["r"], round(0.2 / 0.7, 2))

    def test_a_930_breakout_is_not_a_case(self):
        bars = minutes("09:30", "09:35", 9.9, 10.0, 9.8, 9.9) + minutes("09:35", "09:40", 10.0, 10.2, 9.9, 10.1) \
            + minutes("09:40", "16:00", 10.1, 10.2, 10.0, 10.1)
        r = vwapentry.simulate(bars)
        self.assertEqual((r["status"], r["breakout_time"]), ("breakout", "09:35"))
        self.assertNotIn("entry", r)

    def test_no_close_below_vwap_means_no_signal(self):
        bars = minutes("09:30", "09:35", 9.9, 10.0, 9.8, 9.9) + minutes("09:35", "16:00", 9.95, 9.99, 9.9, 9.97)
        self.assertEqual(vwapentry.simulate(bars)["status"], "no_signal")

    def test_reclaim_after_1130_is_too_late(self):
        bars = (minutes("09:30", "09:35", 9.9, 10.0, 9.8, 9.9) + minutes("09:35", "11:30", 9.4, 9.5, 9.3, 9.4)
                + minutes("11:30", "16:00", 9.9, 9.99, 9.85, 9.95))
        self.assertEqual(vwapentry.simulate(bars)["status"], "no_signal")

    def test_the_window_opens_at_945(self):
        # below VWAP at 9:35, back above at 9:40: too early; the dip still counts, so the 9:45 bar signals
        bars = (minutes("09:30", "09:35", 9.9, 10.0, 9.8, 9.9) + minutes("09:35", "09:40", 9.5, 9.6, 9.4, 9.5)
                + minutes("09:40", "16:00", 9.95, 9.99, 9.9, 9.98))
        r = vwapentry.simulate(bars)
        self.assertEqual((r["signal_time"], r["entry_time"], r["stop"]), ("09:45", "09:50", 9.4))

    def test_day_not_over_is_incomplete(self):
        self.assertEqual(vwapentry.simulate(MORNING)["status"], "incomplete")
        self.assertEqual(vwapentry.simulate(MORNING + LATER + minutes("10:30", "13:00", 10, 10.2, 9.9, 10.1))
                         ["status"], "incomplete")
        self.assertEqual(vwapentry.simulate([])["status"], "no_data")

    def test_yahoo_bars_without_an_open_use_the_previous_close(self):
        bars = [{k: v for k, v in b.items() if k != "open"} for b in MORNING + LATER
                + minutes("10:30", "16:00", 10.0, 10.2, 9.9, 10.1)]
        r = vwapentry.simulate(bars)
        self.assertEqual((r["entry_time"], r["entry"]), ("10:15", 9.9))  # the 10:14 bar's close


DAY_CASE = MORNING + LATER + minutes("10:30", "11:00", 10.5, 11.0, 10.4, 10.9) \
    + minutes("11:00", "16:00", 11.2, 11.4, 11.1, 11.3)
DAY_BREAKOUT = minutes("09:30", "09:35", 9.9, 10.0, 9.8, 9.9) + minutes("09:35", "16:00", 10.1, 10.3, 10.0, 10.2)


class Run(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.reads, self.log = self.dir / "reads", self.dir / "logs" / "vwap.jsonl"
        for sym, mat in (("AAA", 4), ("BBB", 4), ("CCC", 2), ("DDD", 4)):
            p = self.reads / DAY.isoformat() / f"{sym}.json"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps({**form(ticker=sym, materiality=mat), "id": f"{DAY}/{sym}"}))
        self.days = {"AAA": DAY_CASE, "BBB": DAY_BREAKOUT, "CCC": DAY_CASE, "DDD": MORNING}  # DDD isn't over yet
        self.fetched = []

    def fetch(self, symbol, day):
        self.fetched.append(symbol)
        return self.days[symbol]

    def run_it(self):
        return vwapentry.run(DAY.isoformat(), DAY.isoformat(), fetch=self.fetch, log=self.log, root=self.reads)

    def test_only_passing_reads_and_each_once(self):
        first = self.run_it()
        self.assertEqual({r["symbol"]: r["status"] for r in first["rows"]},
                         {"AAA": "target", "BBB": "breakout", "DDD": "incomplete"})  # CCC fails the gate
        self.assertEqual(first["logged"], 2)
        self.assertNotIn("CCC", self.fetched)
        self.fetched.clear()
        second = self.run_it()
        self.assertEqual((second["logged"], self.fetched), (0, ["DDD"]))
        self.assertEqual(len(vwapentry.load(self.log)), 2)

    def test_summary_counts_cases_and_r(self):
        self.run_it()
        s = vwapentry.summary(vwapentry.load(self.log))
        self.assertEqual((s["passing_reads"], s["breakouts_at_930"], s["cases"], s["entries"], s["wins"]),
                         (2, 1, 1, 1, 1))
        self.assertEqual(s["total_r"], 2.0)
        self.assertEqual(s["trades"][0]["id"], f"{DAY}/AAA")

    def test_a_feed_error_is_retried(self):
        def broken(symbol, day):
            raise ValueError("feed down")
        r = vwapentry.run(DAY.isoformat(), DAY.isoformat(), fetch=broken, log=self.log, root=self.reads)
        self.assertEqual((r["logged"], {x["status"] for x in r["rows"]}), (0, {"no_data"}))


if __name__ == "__main__":
    unittest.main()
