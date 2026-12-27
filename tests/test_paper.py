import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date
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

    def round_trip(self, now=NOW):
        """10 shares bought at 53.05 and sold at 54.10."""
        self.order("CRWV", "buy", 10, limit=53.10, quotes={"CRWV": (53.00, 53.05)}, now=now)
        return self.order("CRWV", "sell", 10, "market", quotes={"CRWV": (54.10, 54.20)}, now=now)

    def test_a_buy_fills_at_the_ask_and_moves_cash(self):
        r = self.order("crwv", "buy", 10, limit=53.10, quotes={"CRWV": (53.00, 53.05)})
        self.assertEqual(r["fill"]["price"], 53.05)
        st = paper.load(self.path)
        self.assertEqual(st["cash"], 1500 - 530.5)
        self.assertEqual(st["positions"]["CRWV"]["qty"], 10)

    def test_a_missed_limit_is_refused_and_leaves_nothing_resting(self):
        r = self.order("CRWV", "buy", 10, limit=52.90, quotes={"CRWV": (52.85, 53.00)})
        self.assertIn("misses the limit", r["refused"])
        self.assertEqual(paper.load(self.path)["orders"], [])

    def test_bad_orders_raise(self):
        with self.assertRaisesRegex(ValueError, "needs a quote"):
            self.order("CRWV", "buy", 10, limit=53)
        with self.assertRaisesRegex(ValueError, "a sell with a stop price"):
            self.order("CRWV", "buy", 10, "stop_market", stop=53.01)
        with self.assertRaisesRegex(ValueError, "type one of"):
            self.order("CRWV", "buy", 10, "stop_limit", limit=54, stop=53.01)
        with self.assertRaisesRegex(ValueError, "0 of CRWV free to sell"):
            self.order("CRWV", "sell", 10, "market", quotes={"CRWV": (54.10, 54.20)})

    def test_not_enough_cash(self):
        self.cfg["limits"].update(max_order_pct=200, max_daily_deployed_pct=200)
        self.assertIn("not enough paper cash",
                      self.order("CRWV", "buy", 30, limit=53, quotes={"CRWV": (52.9, 53)})["refused"])

    def test_costs_show_the_spread_paid(self):
        self.order("CRWV", "buy", 10, limit=53.10, quotes={"CRWV": (53.00, 53.05)})
        self.assertEqual(paper.costs(paper.load(self.path))["positions"], 0)  # still held
        self.order("CRWV", "sell", 10, "market", quotes={"CRWV": (54.10, 54.20)})
        c = paper.costs(paper.load(self.path))
        self.assertEqual((c["positions"], c["pnl"]), (1, 10.5))
        self.assertEqual(c["mean_spread_pct_of_cost"], 0.14)  # 2.5c in and 5c out on $53.05

    def test_start_refuses_an_existing_account_without_restart(self):
        with self.assertRaisesRegex(ValueError, "--restart"):
            paper.start(10000, self.path, now=NOW)

    def test_restart_keeps_the_old_run_and_resets_the_baselines(self):
        self.round_trip()
        st = paper.start(10000, self.path, now="2026-12-16T16:00:00", restart=True)
        self.assertEqual((st["cash"], st["starting_cash"], st["positions"], st["orders"]), (10000, 10000, {}, []))
        self.assertEqual(st["value"]["peak_value"], 10000)
        prev = st["previous"][0]
        self.assertEqual((prev["started"], prev["starting_cash"], prev["final_value"], prev["closed"]),
                         (NOW, 1500, 1510.5, 1))
        st = paper.start(5000, self.path, now="2026-12-17T16:00:00", restart=True)
        self.assertEqual(len(st["previous"]), 2)

    def test_restart_refuses_while_anything_is_held(self):
        self.order("CRWV", "buy", 10, limit=53.10, quotes={"CRWV": (53.00, 53.05)})
        with self.assertRaisesRegex(ValueError, "still holds"):
            paper.start(10000, self.path, now=NOW, restart=True)

    def test_no_plan_refuses_an_entry(self):
        r = self.order("CRWV", "buy", 1, limit=53, quotes={"CRWV": (52.9, 53)}, plan=False)
        self.assertIn("no exit plan", r["refused"])

    def test_guardrails_apply_blocked_and_size(self):
        self.cfg["blocked"] = [{"name": "test", "symbols": ["SPY"], "until": ""}]
        self.assertIn("blocked", self.order("SPY", "buy", 1, limit=600, quotes={"SPY": (599, 600)})["refused"])
        # 75% of $1,500 is the template's stock order cap
        self.assertIn("exceeds", self.order("CRWV", "buy", 30, limit=53, quotes={"CRWV": (52.9, 53)})["refused"])

    def test_sell_is_reserved_by_the_resting_stop(self):
        self.order("CRWV", "buy", 10, limit=53.10, quotes={"CRWV": (53.00, 53.05)})
        self.order("CRWV", "sell", 10, "stop_market", stop=49.61)
        with self.assertRaisesRegex(ValueError, "resting stop"):
            self.order("CRWV", "sell", 10, limit=54, quotes={"CRWV": (54.1, 54.2)})
        paper.cancel("CRWV", path=self.path)
        r = self.order("CRWV", "sell", 10, limit=54, quotes={"CRWV": (54.1, 54.2)})
        self.assertEqual(r["fill"]["pnl"], round((54.1 - 53.05) * 10, 2))
        self.assertIn("position_closed", r["fill"])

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
                mock.patch.object(paper, "start", lambda *a, **k: ran.append(1) or {}):
            with self.assertRaisesRegex(SystemExit, "CONFLICT"):
                fineprint.cmd_paper(argparse.Namespace(action="start", cash=1500, restart=False))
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
                mock.patch.object(paper, "start", lambda *a, **k: ran.append(1) or {}), \
                mock.patch.object(fineprint, "out", lambda o: None), redirect_stderr(err):
            fineprint.cmd_paper(argparse.Namespace(action="start", cash=1500, restart=False))
        self.assertEqual(ran, [1])
        self.assertIn("couldn't pull", err.getvalue())

    def test_writes_pull_first(self):
        import argparse

        import fineprint
        from fineprint import init, lock

        pulls = []
        mock.patch.object(lock, "held_elsewhere", lambda: None).start()
        self.addCleanup(mock.patch.stopall)
        args = argparse.Namespace(action="start", cash=1500, restart=False)
        with mock.patch.object(init, "remote", lambda p: "https://example.com/private.git"), \
                mock.patch.object(init, "sync", lambda msg, pull_only=False: pulls.append(pull_only)), \
                mock.patch.object(paper, "start", lambda *a, **k: {}), mock.patch.object(fineprint, "out", lambda o: None):
            fineprint.cmd_paper(args)
        self.assertEqual(pulls, [True])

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
        stopped = lambda symbol, state, cfg, now: (False, f"setup drawdown stop: fine-print retired ({symbol})")
        r = self.order("NVDA", "buy", 1, limit=200, quotes={"NVDA": (199.9, 200)}, setup_stop=stopped)
        self.assertEqual(r["refused"], "setup drawdown stop: fine-print retired (NVDA)")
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
        text = record.render(record.summarize([]), paper.summary(paper.load(self.path)))
        self.assertIn("Paper trades (from 2026-11-03, $1,500.00 start)", text)
        self.assertIn("+0.00%", text)


if __name__ == "__main__":
    unittest.main()
