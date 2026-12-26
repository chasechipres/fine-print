import json
import shutil
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from fineprint import fades, gate

ET = ZoneInfo("America/New_York")
DAY = date(2026, 12, 2)


def bar(hhmm, high, low, close):
    h, m = map(int, hhmm.split(":"))
    return {"start": datetime(DAY.year, DAY.month, DAY.day, h, m, tzinfo=ET), "high": high, "low": low,
            "close": close}


def minutes(start, end, high, low, close):
    """One bar per minute from start up to (not including) end."""
    t, stop, out = datetime.strptime(start, "%H:%M"), datetime.strptime(end, "%H:%M"), []
    while t < stop:
        out.append(bar(t.strftime("%H:%M"), high, low, close))
        t += timedelta(minutes=1)
    return out


# Opening range 9:30-9:35: high 10.00, low 9.50. The 9:40 bar closes at 9.40, below the range: the short's entry.
# Risk is 10.00 - 9.40 = 0.60, so the 2R target is 9.40 - 1.20 = 8.20.
OPENING = minutes("09:30", "09:35", 10.0, 9.5, 9.7) + minutes("09:35", "09:40", 9.8, 9.6, 9.7)
ENTRY = [bar("09:40", 9.6, 9.35, 9.4)]


class Simulate(unittest.TestCase):
    def test_clean_fade_to_target(self):
        bars = OPENING + ENTRY + minutes("09:41", "10:00", 9.6, 8.9, 9.0) + [bar("10:00", 9.0, 8.1, 8.3)] \
            + minutes("10:01", "16:00", 8.5, 8.2, 8.3)
        r = fades.simulate(bars)
        self.assertEqual((r["status"], r["entry"], r["entry_time"], r["stop"]), ("target", 9.4, "09:40", 10.0))
        self.assertAlmostEqual(r["target"], 8.2)
        self.assertEqual((r["exit"], r["exit_time"], r["r"]), (8.2, "10:00", 2.0))
        self.assertAlmostEqual(r["mae_r"], 0.33)  # the 9.60 highs after entry: 0.20 against a 0.60 risk

    def test_stop_out(self):
        bars = OPENING + ENTRY + minutes("09:41", "09:45", 9.7, 9.3, 9.5) + [bar("09:45", 10.05, 9.6, 9.9)] \
            + minutes("09:46", "16:00", 9.0, 8.0, 8.1)  # it fades afterwards, too late
        r = fades.simulate(bars)
        self.assertEqual((r["status"], r["exit"], r["exit_time"], r["r"], r["mae_r"]),
                         ("stop", 10.0, "09:45", -1.0, 1.0))

    def test_no_trigger(self):
        bars = OPENING + minutes("09:40", "10:30", 9.9, 9.55, 9.6) + [bar("10:30", 9.6, 9.0, 9.1)] \
            + minutes("10:31", "16:00", 9.2, 9.0, 9.1)  # the first close below the range is at the cutoff: too late
        r = fades.simulate(bars)
        self.assertEqual(r["status"], "no_trigger")
        self.assertNotIn("entry", r)

    def test_time_exit_at_1550(self):
        bars = OPENING + ENTRY + minutes("09:41", "15:50", 9.5, 9.0, 9.1) \
            + minutes("15:50", "16:00", 11.0, 9.0, 10.9)  # after the exit time: ignored
        r = fades.simulate(bars)
        self.assertEqual((r["status"], r["exit"], r["exit_time"]), ("time", 9.1, "15:49"))
        self.assertAlmostEqual(r["r"], 0.5)  # (9.40 - 9.10) / 0.60
        self.assertAlmostEqual(r["mae_r"], 0.17)

    def test_bar_touching_stop_and_target_counts_as_the_stop(self):
        bars = OPENING + ENTRY + [bar("09:41", 10.1, 8.0, 8.5)] + minutes("09:42", "16:00", 8.5, 8.0, 8.1)
        r = fades.simulate(bars)
        self.assertEqual((r["status"], r["exit"], r["r"]), ("stop", 10.0, -1.0))

    def test_day_not_over_is_incomplete(self):
        self.assertEqual(fades.simulate(OPENING + minutes("09:40", "10:00", 9.9, 9.55, 9.6))["status"], "incomplete")
        self.assertEqual(fades.simulate(OPENING + ENTRY + minutes("09:41", "13:00", 9.5, 9.0, 9.1))["status"],
                         "incomplete")

    def test_no_bars_is_no_data(self):
        self.assertEqual(fades.simulate([])["status"], "no_data")

    def test_target_follows_gate_constant(self):
        bars = OPENING + ENTRY + minutes("09:41", "16:00", 9.5, 9.0, 9.1)
        with mock.patch.object(gate, "TARGET_R", 1.0):
            self.assertAlmostEqual(fades.simulate(bars)["target"], 8.8)


FADE_DAY = OPENING + ENTRY + [bar("09:41", 9.0, 8.1, 8.2)] + minutes("09:42", "16:00", 8.5, 8.2, 8.3)
FLAT_DAY = OPENING + minutes("09:40", "16:00", 9.9, 9.6, 9.7)


class Run(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.reads, self.log = self.dir / "reads", self.dir / "logs" / "fades.jsonl"
        for sym, fit, cat in (("AAA", "over", "none_found"), ("BBB", "fits", "earnings"), ("CCC", "over", "guidance")):
            p = self.reads / DAY.isoformat() / f"{sym}.json"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps({"id": f"{DAY}/{sym}", "ticker": sym, "gap_fits_news": fit, "catalyst_type": cat,
                                     "materiality": 3, "gap_pct": 6.0}))
        self.days = {"AAA": FADE_DAY, "BBB": FLAT_DAY, "CCC": OPENING + ENTRY}  # CCC's day isn't over yet
        self.fetched = []

    def fetch(self, symbol, day):
        self.fetched.append(symbol)
        return self.days[symbol]

    def run_it(self):
        return fades.run(DAY.isoformat(), DAY.isoformat(), fetch=self.fetch, log=self.log, root=self.reads)

    def test_logs_finished_days_once(self):
        first = self.run_it()
        self.assertEqual((first["reads"], first["logged"]), (3, 2))
        self.assertEqual({r["symbol"]: r["status"] for r in first["rows"]},
                         {"AAA": "target", "BBB": "no_trigger", "CCC": "incomplete"})
        self.assertEqual([r["symbol"] for r in fades.load(self.log)], ["AAA", "BBB"])
        self.fetched.clear()
        second = self.run_it()
        self.assertEqual(second["logged"], 0)
        self.assertEqual(self.fetched, ["CCC"])  # the logged ones aren't fetched or simulated again
        self.assertEqual(len(fades.load(self.log)), 2)

    def test_summary_splits_over_from_fits(self):
        self.run_it()
        s = fades.summary(fades.load(self.log))
        self.assertEqual(s["by_gap_fits_news"]["over"],
                         {"samples": 1, "triggered": 1, "trigger_rate": 1.0, "wins": 1, "win_rate": 1.0,
                          "avg_r": 2.0, "avg_r_net": 1.93, "avg_pct": round(1.2 / 9.4 * 100, 2), "avg_mae_r": 0.0})
        self.assertEqual(s["by_gap_fits_news"]["fits"]["trigger_rate"], 0.0)
        self.assertIsNone(s["by_gap_fits_news"]["fits"]["avg_r"])
        self.assertEqual(set(s["by_catalyst"]), {"none_found", "earnings"})
        self.assertEqual(s["all"]["samples"], 2)


if __name__ == "__main__":
    unittest.main()
