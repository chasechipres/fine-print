import json
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

from fineprint import afterhours as ah
from fineprint import gate
from tests.test_reads import form

ET = ah.ET
REPORT, READ = date(2026, 12, 7), date(2026, 12, 8)  # a Monday evening and the Tuesday after


def bars(day, start, end, o, h, l, c):
    """One 5-minute bar from start up to (not including) end."""
    t = datetime(day.year, day.month, day.day, *map(int, start.split(":")), tzinfo=ET)
    stop = datetime(day.year, day.month, day.day, *map(int, end.split(":")), tzinfo=ET)
    out = []
    while t < stop:
        out.append({"start": t, "open": o, "high": h, "low": l, "close": c})
        t += timedelta(minutes=5)
    return out


def one(day, hhmm, o, h, l, c):
    return bars(day, hhmm, (datetime.strptime(hhmm, "%H:%M") + timedelta(minutes=5)).strftime("%H:%M"), o, h, l, c)


# Range 16:00-16:30 (no news time: the close): high 10.00, low 9.00. The 16:45 bar closes at 10.20, above the
# range: the entry.
# Risk 1.20, so the 2R target is 12.60; $75 at risk buys 62 shares (the $1,125 cap would allow 110).
RANGE = bars(REPORT, "16:00", "16:30", 9.5, 10.0, 9.0, 9.5)
WAIT = bars(REPORT, "16:30", "16:45", 9.8, 9.95, 9.6, 9.9)
ENTRY = one(REPORT, "16:45", 9.9, 10.3, 9.9, 10.2)
QUIET_AH = bars(REPORT, "16:50", "20:00", 10.2, 10.5, 9.8, 10.1)
QUIET_PRE = bars(READ, "04:00", "09:30", 10.2, 10.6, 9.6, 10.3)
QUIET_DAY = bars(READ, "09:30", "16:00", 10.3, 11.0, 9.5, 10.8)


def sim(b, added=None, account=1500.0, max_cost=1125.0):
    return ah.simulate(b, REPORT, READ, account, max_cost, added)


class Simulate(unittest.TestCase):
    def test_target_after_hours(self):
        r = sim(RANGE + WAIT + ENTRY + one(REPORT, "16:50", 10.2, 11.0, 10.1, 10.9)
                + one(REPORT, "16:55", 11.0, 12.7, 10.9, 12.5) + QUIET_PRE + QUIET_DAY)
        self.assertEqual((r["range_high"], r["range_low"], r["entry"], r["entry_time"], r["stop"]),
                         (10.0, 9.0, 10.2, "2026-12-07 16:45", 9.0))
        self.assertAlmostEqual(r["target"], 12.6)
        self.assertEqual((r["status"], r["exit"], r["exit_time"], r["exit_session"], r["shares"]),
                         ("target", 12.6, "2026-12-07 16:55", "extended", 62))
        self.assertEqual((r["r"], r["pnl"]), (2.0, 148.8))
        # 0.5% off both fills: in at 10.251, out at 12.537
        self.assertEqual((r["r_slip"], r["pnl_slip"]), (1.91, 141.73))

    def test_extended_stop_needs_a_close(self):
        wick = one(REPORT, "17:00", 10.0, 10.1, 8.5, 9.5)  # trades through the stop but closes above it
        r = sim(RANGE + WAIT + ENTRY + bars(REPORT, "16:50", "17:00", 10.2, 10.3, 10.0, 10.1) + wick
                + bars(REPORT, "17:05", "20:00", 9.6, 9.9, 9.2, 9.5) + bars(READ, "04:00", "08:00", 9.5, 9.6, 9.1, 9.3)
                + one(READ, "08:00", 9.3, 9.3, 8.8, 8.9) + QUIET_DAY)
        self.assertEqual((r["status"], r["exit"], r["exit_time"], r["exit_session"]),
                         ("stop", 8.9, "2026-12-08 08:00", "extended"))
        self.assertEqual(r["r"], -1.08)  # a close below the stop exits worse than the stop

    def test_regular_session_stop_on_a_touch(self):
        r = sim(RANGE + WAIT + ENTRY + QUIET_AH + QUIET_PRE + one(READ, "09:30", 9.8, 9.9, 8.95, 9.4) + QUIET_DAY[1:])
        self.assertEqual((r["status"], r["exit"], r["exit_time"], r["exit_session"], r["r"]),
                         ("stop", 9.0, "2026-12-08 09:30", "regular", -1.0))
        # gapped through at the open: out at the open
        r = sim(RANGE + WAIT + ENTRY + QUIET_AH + QUIET_PRE + one(READ, "09:30", 8.7, 9.2, 8.6, 9.1) + QUIET_DAY[1:])
        self.assertEqual((r["status"], r["exit"]), ("stop", 8.7))

    def test_a_regular_bar_touching_both_counts_as_the_stop(self):
        r = sim(RANGE + WAIT + ENTRY + QUIET_AH + QUIET_PRE + one(READ, "09:30", 10.0, 13.0, 8.9, 12.0)
                + QUIET_DAY[1:])
        self.assertEqual(r["status"], "stop")

    def test_out_by_1550(self):
        r = sim(RANGE + WAIT + ENTRY + QUIET_AH + QUIET_PRE + QUIET_DAY)
        self.assertEqual((r["status"], r["exit"], r["exit_time"], r["exit_session"]),
                         ("time", 10.8, "2026-12-08 15:45", "regular"))
        self.assertEqual(r["r"], 0.5)
        self.assertEqual(r["r_slip"], 0.46)  # only the entry, after hours, pays the slippage

    def test_no_trigger_by_1955(self):
        flat = RANGE + bars(REPORT, "16:30", "20:00", 9.8, 10.2, 9.6, 9.9)  # highs above, no close above
        self.assertEqual(sim(flat + QUIET_PRE)["status"], "no_trigger")
        self.assertEqual(sim(RANGE + bars(REPORT, "16:30", "18:00", 9.8, 9.9, 9.6, 9.9))["status"], "incomplete")
        late = flat + one(REPORT, "20:00", 9.9, 10.6, 9.9, 10.5)  # the 20:00 bar is past the window
        self.assertEqual(sim(late + QUIET_PRE)["status"], "no_trigger")

    def test_no_entry_before_the_candidate_was_logged(self):
        later = one(REPORT, "17:30", 10.0, 10.4, 10.0, 10.3)
        b = RANGE + WAIT + ENTRY + bars(REPORT, "16:50", "17:30", 9.9, 9.95, 9.7, 9.9) + later + QUIET_PRE + QUIET_DAY
        added = datetime(2026, 12, 7, 16, 50, tzinfo=ET)  # the 16:45 bar closed at 16:50, as it was logged
        self.assertEqual(sim(b, added)["entry_time"], "2026-12-07 17:30")
        self.assertEqual(sim(b, added - timedelta(seconds=1))["entry_time"], "2026-12-07 16:45")

    def test_still_running(self):
        self.assertEqual(sim(RANGE + WAIT + ENTRY + QUIET_AH + QUIET_PRE)["status"], "incomplete")
        self.assertEqual(sim(RANGE)["status"], "incomplete")
        self.assertEqual(sim([])["status"], "incomplete")

    def test_no_range(self):
        self.assertEqual(sim(bars(REPORT, "16:30", "20:00", 9.8, 9.9, 9.6, 9.9))["status"], "no_range")

    def test_the_range_starts_with_the_news(self):
        news = datetime(2026, 12, 7, 16, 7, tzinfo=ET)  # mid-bar: the range starts with the 16:10 bar
        auction = one(REPORT, "16:00", 9.5, 9.6, 5.0, 9.5)  # the closing-auction print and pre-news trading
        pre_news = one(REPORT, "16:05", 9.5, 11.0, 9.4, 9.5)
        rng = bars(REPORT, "16:10", "16:40", 9.5, 10.0, 9.0, 9.5)
        b = auction + pre_news + rng + one(REPORT, "16:40", 9.9, 10.3, 9.9, 10.2) + QUIET_AH + QUIET_PRE + QUIET_DAY
        r = ah.simulate(b, REPORT, READ, 1500.0, 1125.0, news_at=news)
        self.assertEqual((r["range_start"], r["range_high"], r["range_low"], r["entry_time"]),
                         ("16:10", 10.0, 9.0, "2026-12-07 16:40"))
        # the fixed 16:00 range took in both bars: a $5 stop and no entry
        self.assertEqual((sim(b)["range_low"], sim(b)["status"]), (5.0, "no_trigger"))
        # news on a bar boundary starts the range with that bar; none before the close
        self.assertEqual(ah.range_start(REPORT, datetime(2026, 12, 7, 16, 5, tzinfo=ET)).strftime("%H:%M"), "16:05")
        self.assertEqual(ah.range_start(REPORT, datetime(2026, 12, 7, 15, 58, tzinfo=ET)).strftime("%H:%M"), "16:00")
        self.assertEqual(ah.range_start(REPORT, None).strftime("%H:%M"), "16:00")

    def test_no_entry_bar_after_the_range(self):
        late = bars(REPORT, "19:25", "20:00", 9.5, 10.0, 9.0, 9.5)
        # news at 19:25: the range ends at 19:55, so only the 19:55 bar can enter
        r = ah.simulate(late[:-1] + one(REPORT, "19:55", 9.9, 10.3, 9.9, 10.2) + QUIET_PRE + QUIET_DAY, REPORT, READ,
                        1500.0, 1125.0, news_at=datetime(2026, 12, 7, 19, 25, tzinfo=ET))
        self.assertEqual(r["entry_time"], "2026-12-07 19:55")
        # news at 19:30: the range can't finish by 19:55
        r = ah.simulate(late + QUIET_PRE, REPORT, READ, 1500.0, 1125.0,
                        news_at=datetime(2026, 12, 7, 19, 30, tzinfo=ET))
        self.assertEqual((r["range_start"], r["status"]), ("19:30", "no_trigger"))

    def test_sizing_and_the_order_cap(self):
        tight = bars(REPORT, "16:00", "16:30", 10.0, 10.0, 9.95, 10.0)
        r = sim(tight + one(REPORT, "16:30", 10.0, 10.1, 10.0, 10.05) + QUIET_AH + QUIET_PRE + QUIET_DAY)
        self.assertEqual((r["shares"], r["capped_by"]), (111, "max order $1125"))  # $75 / 0.10 = 750, capped
        r = sim(RANGE + WAIT + ENTRY + QUIET_AH + QUIET_PRE + QUIET_DAY, account=10.0)
        self.assertEqual((r["status"], r["shares"]), ("size_0", 0))


ANNOUNCED = datetime(2026, 12, 7, 16, 5, tzinfo=ET)
EVENING = datetime(2026, 12, 7, 16, 25, tzinfo=ET)


def read(**over):
    r = form(**{"catalyst_type": "earnings", "quality": "operational", "guidance_change_pct": None,
                "gap_fits_news": "fits", "materiality": 3, "gap_pct": 12.0, **over})
    return {**r, "id": f"{READ}/{r['ticker']}", "revision": 0}


class Add(unittest.TestCase):
    def setUp(self):
        self.log = Path(tempfile.mkdtemp()) / "afterhours.jsonl"

    def add(self, r=None, news_at=ANNOUNCED, now=EVENING):
        return ah.add(r or read(), news_at, 1500.0, 1125.0, now=now, log=self.log)

    def test_logs_a_candidate(self):
        c = self.add()
        self.assertEqual((c["kind"], c["id"], c["report_day"], c["read_day"], c["account"], c["max_cost"]),
                         ("candidate", "2026-12-08/ORCL", "2026-12-07", "2026-12-08", 1500.0, 1125.0))
        self.assertTrue(c["earnings_path"])
        self.assertEqual(ah.load(self.log), [c])
        with self.assertRaisesRegex(ValueError, "already"):
            self.add()

    def test_only_reads_that_pass_the_gate(self):
        with self.assertRaisesRegex(ValueError, "fails the gate"):
            self.add(read(gap_fits_news="over"))

    def test_only_news_after_the_close(self):
        with self.assertRaisesRegex(ValueError, "before the 16:00 close"):
            self.add(news_at=datetime(2026, 12, 7, 15, 55, tzinfo=ET))
        with self.assertRaisesRegex(ValueError, "before the 16:00 close"):
            self.add(news_at=datetime(2026, 12, 8, 7, 0, tzinfo=ET), now=datetime(2026, 12, 8, 7, 5, tzinfo=ET))

    def test_the_read_is_for_the_next_trading_day(self):
        with self.assertRaisesRegex(ValueError, "next trading day"):
            self.add(read() | {"id": f"{REPORT}/ORCL"})

    def test_logged_before_the_window_closes(self):
        with self.assertRaisesRegex(ValueError, "before 19:55"):
            self.add(now=datetime(2026, 12, 7, 20, 0, tzinfo=ET))
        with self.assertRaisesRegex(ValueError, "before 19:55"):
            self.add(now=datetime(2026, 12, 8, 6, 0, tzinfo=ET))
        self.add(now=datetime(2026, 12, 7, 19, 59, tzinfo=ET))

    def test_naive_news_time_is_et(self):
        self.assertEqual(self.add(news_at=datetime(2026, 12, 7, 16, 5))["news_at"], "2026-12-07T16:05-05:00")


class RunAndSummary(unittest.TestCase):
    def setUp(self):
        self.log = Path(tempfile.mkdtemp()) / "afterhours.jsonl"
        ah.add(read(), ANNOUNCED, 1500.0, 1125.0, now=EVENING, log=self.log)
        ah.add(read(ticker="NAVN"), ANNOUNCED, 1500.0, 1125.0, now=EVENING, log=self.log)

    def test_logs_only_finished_results_once(self):
        finished = RANGE + WAIT + ENTRY + QUIET_AH + QUIET_PRE + QUIET_DAY

        def fetch(sym, report_day, read_day):
            self.assertEqual((report_day, read_day), (REPORT, READ))
            return finished if sym == "ORCL" else finished[:-20]  # NAVN's day isn't over

        out = ah.run(fetch, self.log)
        self.assertEqual((out["simulated"], out["logged"]), (2, 1))
        self.assertEqual(ah.run(fetch, self.log)["simulated"], 1)  # ORCL is done; NAVN is tried again
        rows = {r["symbol"]: r for r in ah.rows(self.log)}
        self.assertEqual((rows["ORCL"]["status"], rows["NAVN"]["status"]), ("time", "pending"))
        self.assertEqual(rows["ORCL"]["range_start"], "16:05")  # from the logged news time

    def test_a_feed_error_is_retried(self):
        def down(*a):
            raise ValueError("set ALPACA_API_KEY_ID")

        out = ah.run(down, self.log)
        self.assertEqual((out["logged"], out["rows"][0]["status"]), (0, "no_data"))

    def test_summary_next_to_the_930_trades(self):
        ah.run(lambda *a: RANGE + WAIT + ENTRY + QUIET_AH + QUIET_PRE + QUIET_DAY, self.log)
        journal = [{"action": "trade", "symbol": "ORCL", "time": "2026-12-08T06:40:00",
                    "source": "read:2026-12-08/ORCL"},
                   {"action": "exit", "symbol": "ORCL", "time": "2026-12-08T12:00:00", "pnl": -20.0}]
        s = ah.summary(ah.rows(self.log), journal)
        self.assertEqual({k: s["afterhours"][k] for k in ("candidates", "finished", "triggered", "wins", "pnl")},
                         {"candidates": 2, "finished": 2, "triggered": 2, "wins": 2, "pnl": 74.4})
        self.assertEqual(s["orb_930_same_reads"], {"traded": 1, "wins": 0, "pnl": -20.0})
        pairs = {p["id"]: p for p in s["reads"]}
        self.assertEqual(pairs["2026-12-08/ORCL"]["orb_930"], {"traded": True, "pnl": -20.0})
        self.assertEqual(pairs["2026-12-08/NAVN"]["orb_930"], {"traded": False, "pnl": None})
        json.dumps(s)


if __name__ == "__main__":
    unittest.main()
