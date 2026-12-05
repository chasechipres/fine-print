import unittest
from datetime import date, datetime, timedelta

from fineprint import gate, guardrails, overnight, reads
from tests.test_reads import form

ET = guardrails.ET
MON = date(2026, 12, 7)  # the first day after a 23/5 overnight session (Sunday 21:00 - Monday 04:00 ET)


def bar(day, hh, mm, close, volume=100):
    return {"start": datetime(day.year, day.month, day.day, hh, mm, tzinfo=ET), "high": close, "low": close,
            "close": close, "volume": volume}


def session(day, close=100.0, pre_volume=1000):
    """A prior day: pre-market (04:00-09:00, pre_volume in all), the regular session closing at `close`."""
    return [bar(day, 4, 0, close, pre_volume / 2), bar(day, 8, 55, close, pre_volume / 2),
            bar(day, 9, 30, close, 5000), bar(day, 15, 55, close, 5000)]


class Measure(unittest.TestCase):
    """Prev close 100 (Friday); the 9:00 scan shows 110, a +10% gap."""

    def history(self, pre_volume=1000):
        fri = date(2026, 12, 4)
        days = [fri - timedelta(days=d) for d in range(0, 14) if (fri - timedelta(days=d)).weekday() < 5]
        return [b for d in days for b in session(d, pre_volume=pre_volume)]

    def test_gap_formed_overnight(self):
        bars = self.history() + [bar(date(2026, 12, 6), 21, 0, 104, 3000), bar(MON, 3, 55, 108, 2000),
                                 bar(MON, 8, 55, 110, 4000)]
        o = overnight.measure(bars, MON, 110, 10.0, "alpaca")
        self.assertEqual(o["gap_at_4am_pct"], 8.0)
        self.assertEqual(o["overnight_share"], 0.8)
        self.assertEqual(o["gap_formed"], "overnight")
        self.assertEqual(o["overnight_volume"], 5000)
        self.assertEqual(o["premarket_volume_avg"], 1000)
        self.assertEqual(o["overnight_volume_rel"], 5.0)
        self.assertEqual(o["source"], "alpaca")
        self.assertEqual(reads.validate(form(overnight=o)), [])

    def test_gap_formed_in_the_premarket(self):
        bars = self.history() + [bar(date(2026, 12, 6), 22, 0, 101, 50), bar(MON, 7, 0, 110, 9000)]
        o = overnight.measure(bars, MON, 110, 10.0, "alpaca")
        self.assertEqual((o["gap_at_4am_pct"], o["overnight_share"], o["gap_formed"]), (1.0, 0.1, "premarket"))
        self.assertEqual(o["overnight_volume_rel"], 0.05)

    def test_after_hours_counts_toward_the_gap_by_4am(self):
        # Earnings after Friday's close: the after-hours price is the 4 AM price when nothing traded overnight.
        bars = self.history() + [bar(date(2026, 12, 4), 16, 30, 109, 20000), bar(MON, 8, 0, 110)]
        o = overnight.measure(bars, MON, 110, 10.0, "yahoo")
        self.assertEqual((o["gap_at_4am_pct"], o["gap_formed"]), (9.0, "overnight"))
        self.assertIsNone(o["overnight_volume"])      # no overnight bars: unknown, not zero
        self.assertIsNone(o["overnight_volume_rel"])
        self.assertEqual(o["premarket_volume_avg"], 1000)

    def test_baseline_uses_the_last_ten_sessions(self):
        bars = self.history(pre_volume=1000) + session(date(2026, 11, 13), pre_volume=10**9)  # older: left out
        self.assertEqual(overnight.measure(bars, MON, 110, 10.0)["premarket_volume_avg"], 1000)

    def test_no_data_falls_back_to_nulls(self):
        o = overnight.measure([], MON, 110, 10.0, "alpaca")
        self.assertEqual(o, dict.fromkeys(overnight.FIELDS))
        self.assertEqual(reads.validate(form(overnight=o)), [])

    def test_no_trades_after_the_close(self):
        o = overnight.measure(self.history() + [bar(MON, 8, 0, 110)], MON, 110, 10.0, "alpaca")
        self.assertIsNone(o["gap_at_4am_pct"])
        self.assertIsNone(o["gap_formed"])

    def test_gap_stays_measured_from_the_official_close(self):
        # Overnight trades don't move the reference: prev close = scan price / (1 + gap).
        bars = self.history() + [bar(MON, 2, 0, 105, 10)]
        o = overnight.measure(bars, MON, 110, 10.0)
        self.assertEqual(o["gap_at_4am_pct"], 5.0)
        self.assertEqual(o["overnight_share"], 0.5)


class ReadsAndCalibration(unittest.TestCase):
    def test_validation(self):
        self.assertEqual(reads.validate(form()), [])  # optional: older reads stay valid
        errs = reads.validate(form(overnight={"gap_formed": "noon", "overnight_volume": "lots", "extra": 1}))
        self.assertEqual(len(errs), 3)
        self.assertTrue(reads.validate(form(overnight=[1])))

    def test_calibration_groups(self):
        night = {**dict.fromkeys(overnight.FIELDS), "gap_formed": "overnight", "overnight_volume_rel": 3.0}
        rs = [{**form(), "id": "2026-12-07/ORCL", "overnight": night},
              {**form(ticker="NKE"), "id": "2026-12-07/NKE",
               "overnight": {**night, "gap_formed": "premarket", "overnight_volume_rel": 0.2}},
              {**form(ticker="AMD"), "id": "2026-12-07/AMD"}]
        journal = [{"time": "2026-12-07T06:40:00", "symbol": "ORCL", "action": "trade",
                    "source": "read:2026-12-07/ORCL"},
                   {"time": "2026-12-07T12:45:00", "symbol": "ORCL", "action": "exit", "pnl": 30.0}]
        c = reads.calibration(rs, journal, verdict=gate.passes)
        self.assertEqual(c["by_gap_formed"]["overnight"],
                         {"reads": 1, "passed": 1, "traded": 1, "wins": 1, "pnl": 30.0})
        self.assertEqual(set(c["by_gap_formed"]), {"overnight", "premarket", "unknown"})
        self.assertEqual(set(c["by_overnight_volume"]), {">=2x", "<0.5x", "unknown"})


class Buckets(unittest.TestCase):
    def test_volume_bucket(self):
        self.assertEqual([overnight.volume_bucket(x) for x in (None, 0.1, 0.5, 1.9, 2, 7)],
                         ["unknown", "<0.5x", "0.5-2x", "0.5-2x", ">=2x", ">=2x"])


if __name__ == "__main__":
    unittest.main()
