import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from fineprint import exits, monitor

ET = monitor.ET
MON = datetime(2026, 10, 19, 10, 30, tzinfo=ET)  # a Monday, mid-session


class Clock:
    """now() advances by the interval each time sleep() is called."""

    def __init__(self, t):
        self.t = t

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += timedelta(seconds=s)


class Base(unittest.TestCase):
    def setUp(self):
        d = Path(tempfile.mkdtemp())
        self.plans, self.fired = d / "plans.json", d / "monitor.json"
        self.lines = []

    def run_monitor(self, prices, minutes=3, start=MON, close="16:00"):
        clock = Clock(start)
        quotes = prices if callable(prices) else (lambda syms, t: {s: prices[s] for s in syms if s in prices})
        state = monitor.run(minutes, 60, close, emit=self.lines.append, now=clock.now, sleep=clock.sleep,
                            quotes=quotes, fired_path=self.fired, plans_path=self.plans)
        return state, [json.loads(line) for line in self.lines]

    def plan(self, *a, **k):
        return exits.add(*a, path=self.plans, **k)


class Events(Base):
    def test_plan_levels_bullish_and_bearish(self):
        self.plan("NVDA", "stock", "bullish", 212, 225, "x", price=216)
        self.plan("NVD", "stock", "bearish", 222, 205, "y", price=216)  # an inverse fund, on NVDA's levels
        _, out = self.run_monitor({"NVDA": 211.9})
        got = {(e["event"], e["symbol"]) for e in out[:-1]}
        self.assertEqual(got, {("STOP_HIT", "NVDA")})  # bearish: 1R in profit only at 210
        self.lines.clear()
        self.fired.unlink()
        _, out = self.run_monitor({"NVDA": 209.5})
        self.assertIn(("AT_1R", "NVD", "NVDA"), {(e["event"], e["symbol"], e["underlying"]) for e in out[:-1]})

    def test_fires_once_per_level_and_day(self):
        p = self.plan("MU", "stock", "bullish", 880, 950, "x", price=900)
        self.assertEqual(self.run_monitor({"MU": 951})[0], "EVENT")
        self.lines.clear()
        state, out = self.run_monitor({"MU": 952}, minutes=2)
        self.assertEqual((state, len(out)), ("HEARTBEAT", 1))  # handled already: no second wake-up
        self.lines.clear()
        exits.raise_stop("MU", 945, path=self.plans)  # a new level can fire
        _, out = self.run_monitor({"MU": 944})
        self.assertEqual((out[0]["event"], out[0]["level"]), ("STOP_HIT", 945))
        self.assertTrue(p)

    def test_same_day_exit_for_inplay_positions(self):
        self.plan("CRWV", "stock", "bullish", 58, 65, "[inplay] guidance raise", price=60.5)
        state, _ = self.run_monitor({"CRWV": 61}, minutes=5, start=MON.replace(hour=15, minute=40))
        self.assertEqual(state, "EVENT")
        self.assertEqual(json.loads(self.lines[0])["event"], "SAME_DAY_EXIT")
        self.assertEqual(json.loads(self.lines[0])["time"], "15:45")

    def test_entry_level_for_inplay_breakouts(self):
        self.plan("CRWV", "stock", "bullish", 58, 66, "[inplay] guidance raise", price=60.01)
        early = MON.replace(hour=9, minute=45)
        state, out = self.run_monitor({"CRWV": 60.05}, start=early)
        self.assertEqual((state, out[0]["event"], out[0]["level"]), ("EVENT", "ENTRY_LEVEL", 60.01))
        self.lines.clear()
        self.assertEqual(self.run_monitor({"CRWV": 60.2}, minutes=2, start=early)[0], "HEARTBEAT")  # once a day
        self.lines.clear()
        self.fired.unlink()
        self.assertEqual(self.run_monitor({"CRWV": 59.9}, minutes=2, start=early)[0], "HEARTBEAT")  # below it
        self.assertEqual(self.run_monitor({"CRWV": 60.2}, minutes=2)[0], "HEARTBEAT")  # 10:30: entries are over

    def test_same_day_exit_with_the_tag_after_another(self):
        self.plan("CRWV", "stock", "bullish", 58, 65, "[trial] [inplay] guidance raise", price=60.5)
        state, _ = self.run_monitor({"CRWV": 61}, minutes=5, start=MON.replace(hour=15, minute=40))
        self.assertEqual(state, "EVENT")
        self.assertEqual(json.loads(self.lines[0])["event"], "SAME_DAY_EXIT")

    def test_no_same_day_exit_without_the_tag(self):
        self.plan("CRWV", "stock", "bullish", 58, 65, "a swing", price=60.5)
        state, _ = self.run_monitor({"CRWV": 61}, minutes=5, start=MON.replace(hour=15, minute=40))
        self.assertEqual(state, "HEARTBEAT")


class Terminal(Base):
    def test_idle_closed_heartbeat(self):
        self.assertEqual(self.run_monitor({})[0], "IDLE")
        self.plan("MU", "stock", "bullish", 880, 950, "x", price=900)
        self.assertEqual(self.run_monitor({"MU": 900}, start=MON.replace(hour=9, minute=10))[0], "CLOSED")
        self.assertEqual(self.run_monitor({"MU": 900}, start=MON.replace(hour=12, minute=59), close="13:00")[0],
                         "CLOSED")  # early close: one poll at 12:59, then closed
        state, out = self.run_monitor({"MU": 900}, minutes=3)
        self.assertEqual((state, out[-1]["watching"]), ("HEARTBEAT", ["MU"]))

    def test_feed_down(self):
        self.plan("MU", "stock", "bullish", 880, 950, "x", price=900)
        state, out = self.run_monitor({}, minutes=30)
        self.assertEqual((state, out[-1]["symbols"]), ("FEED_DOWN", ["MU"]))
        self.assertEqual(out[-1]["time"], "10:34")  # five missed polls, a minute apart


class Log(Base):
    def test_runs_are_logged_and_summed(self):
        log = self.fired.parent / "monitor.jsonl"
        self.plan("MU", "stock", "bullish", 880, 950, "x", price=900)
        clock = Clock(MON)
        for px in (900, 951):
            monitor.run(30, 60, emit=self.lines.append, now=clock.now, sleep=clock.sleep,
                        quotes=lambda syms, t, px=px: {"MU": px}, fired_path=self.fired,
                        plans_path=self.plans, log_path=log)
        day = monitor.stats(log)[0]
        self.assertEqual((day["runs"], day["minutes"], day["loop_15min_checks"]), (2, 30, 2))
        self.assertEqual((day["ended"], day["events"]), ({"HEARTBEAT": 1, "EVENT": 1}, {"TARGET_HIT": 1}))
        self.assertEqual(monitor.stats(log, since="2026-10-20"), [])
        (e,) = monitor.level_events(log)
        self.assertEqual((e["event"], e["symbol"], e["level"]), ("TARGET_HIT", "MU", 950))
        self.assertIsNotNone(datetime.fromisoformat(e["at"]).tzinfo)
        self.assertEqual(monitor.level_events(log.with_name("none.jsonl")), [])


if __name__ == "__main__":
    unittest.main()
