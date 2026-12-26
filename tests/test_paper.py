import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date, datetime
from pathlib import Path
from unittest import mock

from fineprint import guardrails, hook, paper, record
from tests import template_guardrails

NOW = "2026-11-03T07:00:00"
TODAY = date(2026, 11, 3)


class Paper(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / "paper.json"
        paper.start(1500, self.path, now=NOW)
        self.cfg = template_guardrails()

    def tearDown(self):
        self.dir.cleanup()

    def order(self, key, side, qty, typ="limit", limit=None, stop=None, quotes=None, plan=True, now=NOW, today=TODAY,
              setup_stop=lambda symbol, state, cfg, now: (True, "ok")):
        return paper.order(key, side, qty, typ, limit, stop, quotes or {}, path=self.path, cfg=self.cfg,
                           today=today, has_plan=lambda s: plan, now=now, setup_stop=setup_stop)

    def test_marketable_buy_fills_at_the_ask_and_moves_cash(self):
        r = self.order("CRWV", "buy", 10, limit=53.10, quotes={"CRWV": (53.00, 53.05)})
        self.assertEqual(r["fill"]["price"], 53.05)
        st = paper.load(self.path)
        self.assertEqual(st["cash"], 1500 - 530.5)
        self.assertEqual(st["positions"]["CRWV"]["qty"], 10)

    def test_share_limit_below_the_ask_rests_until_the_ask_comes_down(self):
        r = self.order("CRWV", "buy", 10, limit=52.90, quotes={"CRWV": (52.85, 53.00)})
        self.assertNotIn("fill", r)
        out = paper.check({"CRWV": (52.80, 52.88)}, path=self.path, now=NOW)
        self.assertEqual(out["fills"][0]["price"], 52.88)

    def test_option_limit_at_the_mid_fills_at_the_limit(self):
        key = "NVDA 2026-11-20 200C"
        r = self.order(key, "buy", 1, limit=1.15, quotes={key: (1.10, 1.20)})
        self.assertEqual(r["fill"]["price"], 1.15)
        self.assertEqual(paper.load(self.path)["cash"], 1500 - 115)

    def test_debit_spread_fills_at_the_net_quote_of_its_legs(self):
        key, lo, hi = "NVDA 2026-11-20 200/210C", "NVDA 2026-11-20 200C", "NVDA 2026-11-20 210C"
        r = self.order(key, "buy", 2, limit=0.55, quotes={lo: (1.00, 1.10), hi: (0.50, 0.55)})
        self.assertEqual(r["fill"]["price"], 0.55)  # net 0.45 x 0.60: a limit above the mid fills at the limit
        st = paper.load(self.path)
        self.assertEqual(st["cash"], 1500 - 110)
        self.assertEqual(st["positions"][key]["mult"], 100)
        out = paper.check({lo: (1.40, 1.50), hi: (0.60, 0.65)}, path=self.path, now=NOW)
        self.assertEqual(out["positions"][key]["mark"], 0.825)
        r = self.order(key, "sell", 2, limit=0.80, quotes={lo: (1.40, 1.50), hi: (0.60, 0.65)})
        self.assertEqual(r["fill"]["price"], 0.80)
        self.assertEqual(r["fill"]["position_closed"]["pnl"], 50.0)

    def test_costs_compare_the_fills_with_the_ask_and_the_bid(self):
        key = "NVDA 2026-11-20 200C"
        self.order(key, "buy", 1, limit=1.15, quotes={key: (1.10, 1.20)})
        self.assertEqual(paper.costs(paper.load(self.path))["positions"], 0)  # still held
        self.order(key, "sell", 1, limit=1.40, quotes={key: (1.40, 1.50)}, now="2026-11-03T08:01:30")
        at = lambda t: datetime.fromisoformat(f"2026-11-03T{t}").astimezone().isoformat()
        events = [{"event": "TARGET_HIT", "symbol": "NVDA", "at": at("08:00:00")},
                  {"event": "AT_1R", "symbol": "NVDA", "at": at("08:01:00")},
                  {"event": "STOP_HIT", "symbol": "AMD", "at": at("08:01:00")},
                  {"event": "STOP_HIT", "symbol": "NVDA", "at": at("08:05:00")}]
        c = paper.costs(paper.load(self.path), events)
        self.assertEqual((c["pnl"], c["pnl_at_ask_and_bid"]), (25.0, 20.0))
        self.assertEqual(c["mean_spread_pct_of_debit"], 8.7)  # 5c in and 5c out on $1.15
        self.assertEqual((c["rows"][0]["exit_delay_s"], c["median_exit_delay_s"]), (90, 90))
        self.assertIsNone(paper.costs(paper.load(self.path))["median_exit_delay_s"])

    def test_costs_leave_out_fills_from_before_the_quotes_were_kept(self):
        key = "NVDA 2026-11-20 200C"
        self.order(key, "buy", 1, limit=1.15, quotes={key: (1.10, 1.20)})
        self.order(key, "sell", 1, limit=1.40, quotes={key: (1.40, 1.50)})
        state = paper.load(self.path)
        del state["orders"][0]["ask"]
        c = paper.costs(state)
        self.assertEqual((c["positions"], c["without_quotes"], c["pnl"]), (0, 1, 0))

    def test_spread_is_capped_by_its_debit_and_needs_long_short_order(self):
        with self.assertRaisesRegex(ValueError, "long the lower strike"):
            paper.parse_key("NVDA 2026-11-20 210/200C")
        self.assertTrue(paper.parse_key("NVDA 2026-11-20 210/200P")["spread"])
        key = "NVDA 2026-11-20 200/210C"
        r = self.order(key, "buy", 1, limit=3.10, quotes={key: (3.00, 3.20)})  # $310 > 8% of $1,500
        self.assertIn("option limit", r["refused"])
        legs = paper._normalized({"key": key, "side": "buy", "type": "limit", "qty": 1, "limit": 1.0})["legs"]
        self.assertEqual([(l["strike"], l["side"]) for l in legs], [(200, "buy"), (210, "sell")])
    def test_start_refuses_an_existing_account_without_restart(self):
        with self.assertRaisesRegex(ValueError, "--restart"):
            paper.start(10000, self.path, now=NOW)

    def test_restart_keeps_the_old_run_and_resets_the_baselines(self):
        key = "NVDA 2026-11-20 200C"
        self.order(key, "buy", 1, limit=1.15, quotes={key: (1.10, 1.20)})
        self.order(key, "sell", 1, limit=1.35, quotes={key: (1.30, 1.40)})
        st = paper.start(10000, self.path, now="2026-12-16T16:00:00", restart=True)
        self.assertEqual((st["cash"], st["starting_cash"], st["positions"], st["orders"]), (10000, 10000, {}, []))
        self.assertEqual(st["value"]["peak_value"], 10000)
        prev = st["previous"][0]
        self.assertEqual((prev["started"], prev["starting_cash"], prev["final_value"], prev["closed"]),
                         (NOW, 1500, 1520.0, 1))
        st = paper.start(5000, self.path, now="2026-12-17T16:00:00", restart=True)
        self.assertEqual(len(st["previous"]), 2)

    def test_restart_refuses_while_anything_is_held_or_open(self):
        key = "NVDA 2026-11-20 200C"
        self.order(key, "buy", 1, limit=1.15, quotes={key: (1.10, 1.20)})
        with self.assertRaisesRegex(ValueError, "still holds"):
            paper.start(10000, self.path, now=NOW, restart=True)
        self.order(key, "sell", 1, limit=1.35, quotes={key: (1.30, 1.40)})
        self.order("CRWV", "buy", 1, limit=50, quotes={"CRWV": (52.9, 53)})  # rests below the ask
        with self.assertRaisesRegex(ValueError, "still holds"):
            paper.start(10000, self.path, now=NOW, restart=True)

    def test_no_plan_refuses_an_entry(self):
        r = self.order("CRWV", "buy", 1, limit=53, quotes={"CRWV": (52.9, 53)}, plan=False)
        self.assertIn("no exit plan", r["refused"])

    def test_guardrails_apply_blocked_and_size(self):
        self.cfg["blocked"] = [{"name": "test", "symbols": ["SPY"], "until": ""}]
        self.assertIn("blocked", self.order("SPY", "buy", 1, limit=600, plan=True)["refused"])
        # 75% of $1,500 is the template's stock order cap
        self.assertIn("exceeds", self.order("CRWV", "buy", 30, limit=53)["refused"])

    def test_sell_is_reserved_by_the_resting_stop(self):
        self.order("CRWV", "buy", 10, limit=53.10, quotes={"CRWV": (53.00, 53.05)})
        self.order("CRWV", "sell", 10, "stop_market", stop=49.61)
        with self.assertRaises(ValueError):
            self.order("CRWV", "sell", 10, limit=54)
        paper.cancel("CRWV", path=self.path)
        r = self.order("CRWV", "sell", 10, limit=54, quotes={"CRWV": (54.1, 54.2)})
        self.assertEqual(r["fill"]["pnl"], round((54.1 - 53.05) * 10, 2))
        self.assertIn("position_closed", r["fill"])

    def test_stop_touched_by_a_low_fills_at_the_stop(self):
        self.order("CRWV", "buy", 10, limit=53.10, quotes={"CRWV": (53.00, 53.05)})
        self.order("CRWV", "sell", 10, "stop_market", stop=49.61)
        out = paper.check({"CRWV": (50.10, 50.15)}, path=self.path, lows=lambda s, t: 49.50, now=NOW)
        self.assertEqual(out["fills"][0]["price"], 49.61)

    def test_gap_through_the_stop_fills_at_the_bid(self):
        self.order("CRWV", "buy", 10, limit=53.10, quotes={"CRWV": (53.00, 53.05)})
        self.order("CRWV", "sell", 10, "stop_market", stop=49.61)
        out = paper.check({"CRWV": (47.00, 47.05)}, path=self.path, now=NOW)
        self.assertEqual(out["fills"][0]["price"], 47.00)
        self.assertEqual(out["value"], round(1500 - 530.5 + 470, 2))

    def test_stop_limit_can_get_stuck(self):
        key = "NVDA 2026-11-20 200C"
        self.order(key, "buy", 1, limit=1.15, quotes={key: (1.10, 1.20)})
        self.order(key, "sell", 1, "stop_limit", limit=0.65, stop=0.75)
        out = paper.check({key: (0.50, 0.60)}, path=self.path, now=NOW)
        self.assertEqual(out["fills"], [])
        self.assertEqual(len(out["stuck_stops"]), 1)

    def test_breakout_entry_rests_until_the_ask_reaches_the_stop(self):
        r = self.order("CRWV", "buy", 10, "stop_limit", limit=53.20, stop=53.01, quotes={"CRWV": (52.80, 52.85)})
        self.assertNotIn("fill", r)
        out = paper.check({"CRWV": (53.05, 53.10)}, path=self.path, now=NOW)
        self.assertEqual(out["fills"][0]["price"], 53.10)

    def test_breakout_touched_by_a_high_fills_at_its_trigger(self):
        self.order("CRWV", "buy", 10, "stop_limit", limit=53.20, stop=53.01, quotes={"CRWV": (52.80, 52.85)})
        out = paper.check({"CRWV": (52.90, 52.95)}, path=self.path, highs=lambda s, t: 53.30, now=NOW)
        self.assertEqual(out["fills"][0]["price"], 53.01)  # it came back: no better than the trigger

    def test_breakout_past_its_limit_rests(self):
        self.order("CRWV", "buy", 10, "stop_limit", limit=53.20, stop=53.01, quotes={"CRWV": (52.80, 52.85)})
        out = paper.check({"CRWV": (53.50, 53.55)}, path=self.path, now=NOW)
        self.assertEqual((out["fills"], out["stuck_stops"], out["entries_past_limit"]), ([], [], [1]))
        self.assertEqual(paper.cancel("CRWV", path=self.path)["cancelled"], [1])

    def test_minute_bars_from_the_placement_minute(self):
        from datetime import datetime, timedelta

        start = datetime.fromisoformat("2026-11-03T09:35:00").astimezone()
        bars = [{"start": start + timedelta(minutes=i), "high": 50 + i, "low": 49 - i} for i in range(3)]
        got = paper._bars_since("X", "2026-11-03T09:36:40", bars=lambda s: bars)
        self.assertEqual([b["high"] for b in got], [51, 52])  # the 9:36 minute counts, 9:35 doesn't

    def test_a_raised_stop_ignores_lows_from_before_it(self):
        from datetime import datetime, timedelta

        self.order("CRWV", "buy", 10, limit=53.10, quotes={"CRWV": (53.00, 53.05)})
        self.order("CRWV", "sell", 10, "stop_market", stop=53.05)  # placed at NOW (07:00), e.g. at breakeven
        t0 = datetime.fromisoformat(NOW).astimezone()
        bars = [{"start": t0 - timedelta(minutes=2), "high": 53.2, "low": 52.9},   # before the stop existed
                {"start": t0 + timedelta(minutes=1), "high": 53.4, "low": 53.1}]
        lows = lambda s, since: min(b["low"] for b in paper._bars_since(s, since, bars=lambda _: bars))  # noqa: E731
        out = paper.check({"CRWV": (53.30, 53.35)}, path=self.path, lows=lows, now=NOW)
        self.assertEqual(out["fills"], [])

    def test_a_stop_placed_mid_minute_ignores_that_minutes_low(self):
        from datetime import datetime, timedelta

        self.order("CRWV", "buy", 10, limit=53.10, quotes={"CRWV": (53.00, 53.05)})
        placed = "2026-11-03T07:00:40"
        paper.order("CRWV", "sell", 10, "stop_market", stop=53.05, quotes={}, path=self.path, cfg=self.cfg,
                    today=TODAY, now=placed)
        st = paper.load(self.path)
        st["checked"] = "2026-11-03T06:59:00"  # an older check, so the placement time is the look-back start
        paper.save(st, self.path)
        minute = datetime.fromisoformat("2026-11-03T07:00:00").astimezone()
        bars = [{"start": minute, "high": 53.2, "low": 52.9}]  # 07:00:00-07:00:59, the dip before 07:00:40
        lows = lambda s, since: min([b["low"] for b in paper._bars_since(s, since, bars=lambda _: bars)],  # noqa: E731
                                    default=None)
        self.assertEqual(paper.check({"CRWV": (53.30, 53.35)}, path=self.path, lows=lows, now=NOW)["fills"], [])
        bars.append({"start": minute + timedelta(minutes=1), "high": 53.1, "low": 53.0})  # after: it counts
        self.assertEqual(paper.check({"CRWV": (53.30, 53.35)}, path=self.path, lows=lows, now=NOW)["fills"][0]["price"],
                         53.05)

    def test_a_breakout_placed_mid_minute_ignores_that_minutes_high(self):
        from datetime import datetime

        paper.order("CRWV", "buy", 10, "stop_limit", limit=53.20, stop=53.01, quotes={}, path=self.path,
                    cfg=self.cfg, today=TODAY, has_plan=lambda s: True, now="2026-11-03T07:00:45")
        st = paper.load(self.path)
        st["checked"] = "2026-11-03T06:59:00"
        paper.save(st, self.path)
        bars = [{"start": datetime.fromisoformat("2026-11-03T07:00:00").astimezone(), "high": 53.30, "low": 52.8}]
        highs = lambda s, since: max([b["high"] for b in paper._bars_since(s, since, bars=lambda _: bars)],  # noqa: E731
                                     default=None)
        out = paper.check({"CRWV": (52.80, 52.85)}, path=self.path, highs=highs, now=NOW)
        self.assertEqual(out["fills"], [])  # 53.30 came before the order existed

    def test_a_pull_conflict_still_refuses(self):
        import argparse

        import fineprint
        from fineprint import init, lock

        def fail(msg, pull_only=False):
            raise ValueError("pull failed; stop and ask the user: CONFLICT (content): state/paper_account.json")

        ran = []
        with mock.patch.object(init, "remote", lambda p: "https://example.com/private.git"), \
                mock.patch.object(init, "sync", fail), mock.patch.object(init, "conflicted", lambda p=None: False), \
                mock.patch.object(lock, "held_elsewhere", lambda: None), \
                mock.patch.object(paper, "check", lambda *a, **k: ran.append(1) or {}):
            with self.assertRaisesRegex(SystemExit, "CONFLICT"):
                fineprint.cmd_paper(argparse.Namespace(action="check", quote=[], key=None, no_bars=True))
        self.assertEqual(ran, [])

    def test_a_failed_pull_warns_and_goes_on(self):
        import argparse
        import io
        from contextlib import redirect_stderr

        import fineprint
        from fineprint import init, lock

        def fail(msg, pull_only=False):
            raise ValueError("pull failed")

        ran, err = [], io.StringIO()
        with mock.patch.object(init, "remote", lambda p: "https://example.com/private.git"), \
                mock.patch.object(init, "sync", fail), mock.patch.object(lock, "held_elsewhere", lambda: None), \
                mock.patch.object(init, "conflicted", lambda p=None: False), \
                mock.patch.object(paper, "check", lambda *a, **k: ran.append(1) or {}), \
                mock.patch.object(fineprint, "out", lambda o: None), redirect_stderr(err):
            fineprint.cmd_paper(argparse.Namespace(action="check", quote=[], key=None, no_bars=True))
        self.assertEqual(ran, [1])
        self.assertIn("couldn't pull", err.getvalue())

    def test_next_minute(self):
        self.assertEqual(paper._next_minute("2026-11-03T07:00:40"), "2026-11-03T07:01:00")
        self.assertEqual(paper._next_minute("2026-11-03T07:00:00"), "2026-11-03T07:00:00")

    def test_writes_pull_first(self):
        import argparse

        import fineprint
        from fineprint import init, lock

        pulls = []
        mock.patch.object(lock, "held_elsewhere", lambda: None).start()
        self.addCleanup(mock.patch.stopall)
        args = argparse.Namespace(action="check", quote=[], key=None, no_bars=True)
        with mock.patch.object(init, "remote", lambda p: "https://example.com/private.git"), \
                mock.patch.object(init, "sync", lambda msg, pull_only=False: pulls.append(pull_only)), \
                mock.patch.object(paper, "check", lambda *a, **k: {}), mock.patch.object(fineprint, "out", lambda o: None):
            fineprint.cmd_paper(args)
        self.assertEqual(pulls, [True])

    def test_buy_stops_are_stop_limits_on_shares(self):
        with self.assertRaisesRegex(ValueError, "stop_limit"):
            self.order("CRWV", "buy", 10, "stop_market", stop=53.01)
        with self.assertRaisesRegex(ValueError, "at or above its stop"):
            self.order("CRWV", "buy", 10, "stop_limit", limit=52.90, stop=53.01)

    def test_daily_loss_stop_refuses_new_entries(self):
        self.order("CRWV", "buy", 20, limit=53.10, quotes={"CRWV": (53.00, 53.05)})
        r = self.order("NVDA", "buy", 1, limit=200, quotes={"CRWV": (30.0, 30.1), "NVDA": (199.9, 200)})
        self.assertRegex(r["refused"], "daily loss stop|drawdown pause")

    def test_weekly_loss_stop_refuses_new_entries_until_monday(self):
        self.order("CRWV", "buy", 10, limit=53.10, quotes={"CRWV": (53.00, 53.05)})
        down = {"CRWV": (38.0, 38.1), "NVDA": (199.9, 200)}  # paper value 1500 -> 1350: -10% (the daily stop is 20%)
        r = self.order("NVDA", "buy", 1, limit=200, quotes=down)
        self.assertRegex(r["refused"], "weekly loss stop: down 10.0% this week")
        self.assertIn("until Monday 2026-11-09", r["refused"])
        self.assertEqual(paper.load(self.path)["value"]["week_start_value"], 1500)
        # The next Monday starts a new week from that day's first value, so it lifts by itself.
        r = self.order("NVDA", "buy", 1, limit=200, quotes=down, now="2026-11-09T09:40:00", today=date(2026, 11, 9))
        self.assertNotIn("refused", r)
        self.assertEqual(paper.load(self.path)["value"]["week_start_value"], 1350)

    def test_weekly_loss_stop_is_configurable_and_zero_turns_it_off(self):
        self.order("CRWV", "buy", 10, limit=53.10, quotes={"CRWV": (53.00, 53.05)})
        down = {"CRWV": (47.0, 47.1), "NVDA": (199.9, 200)}  # -4%: under the default 8%
        self.assertNotIn("refused", self.order("NVDA", "buy", 1, limit=200, quotes=down))
        self.cfg["limits"]["max_weekly_loss_pct"] = 3
        self.assertRegex(self.order("NVDA", "buy", 1, limit=200, quotes=down)["refused"], "weekly loss stop: down 4.0%")
        self.cfg["limits"]["max_weekly_loss_pct"] = 0
        self.assertNotIn("refused", self.order("NVDA", "buy", 1, limit=200, quotes=down))

    def test_setup_drawdown_stop_refuses_entries_but_never_exits(self):
        stopped = lambda symbol, state, cfg, now: (False, f"setup drawdown stop: inplay retired ({symbol})")
        r = self.order("NVDA", "buy", 1, limit=200, quotes={"NVDA": (199.9, 200)}, setup_stop=stopped)
        self.assertEqual(r["refused"], "setup drawdown stop: inplay retired (NVDA)")
        self.order("CRWV", "buy", 10, limit=53.10, quotes={"CRWV": (53.00, 53.05)})

        def never(*a):
            raise AssertionError("an exit must not consult the setup stop")
        r = self.order("CRWV", "sell", 10, limit=52.0, quotes={"CRWV": (53.00, 53.05)}, setup_stop=never)
        self.assertIn("fill", r)

    def test_hook_refuses_real_orders_while_paper_is_on(self):
        event = {"tool_name": "mcp__robinhood-trading__place_equity_order",
                 "tool_input": {"account_number": "X", "symbol": "NKE", "side": "sell", "type": "limit",
                                "quantity": "1", "limit_price": "34"}}
        with mock.patch.object(paper, "PAPER", self.path), mock.patch.object(guardrails, "load", template_guardrails):
            buf = io.StringIO()
            with redirect_stdout(buf):
                hook.pre(event)
        out = json.loads(buf.getvalue())["hookSpecificOutput"]
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn("paper trading", out["permissionDecisionReason"])

    def test_record_renders_the_paper_block(self):
        st = paper.summary(paper.load(self.path))
        text = record.render(record.summarize([]), st["value"], paper=st)
        self.assertIn("Paper trades (from 2026-11-03, $1,500.00 start)", text)
        self.assertIn("+0.00%", text)


if __name__ == "__main__":
    unittest.main()
