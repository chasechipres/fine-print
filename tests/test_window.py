import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path
from unittest import mock

from fineprint import guardrails, hook, paper
from tests import template_guardrails

ET = guardrails.ET
BUY = {"symbol": "NKE", "asset": "stock", "side": "buy", "type": "stop_limit", "quantity": 1, "limit_price": 34.0,
       "dollar_amount": None, "debit_or_credit": None, "legs": []}
SELL = {**BUY, "side": "sell", "type": "stop_market", "limit_price": None}


def at(day, hh, mm):  # December 2026: the 7th is a Monday; the 6th, a Sunday, is the first 23/5 overnight session
    return datetime(2026, 12, day, hh, mm, tzinfo=ET)


class Window(unittest.TestCase):
    def ok(self, order, now, market_hours=None):
        return guardrails.window(order, now, market_hours)[0]

    def test_entries_from_the_open_to_the_entry_cutoff(self):
        self.assertTrue(self.ok(BUY, at(7, 9, 30)))
        self.assertTrue(self.ok(BUY, at(7, 9, 36)))
        self.assertTrue(self.ok(BUY, at(7, 10, 29)))
        self.assertFalse(self.ok(BUY, at(7, 10, 30)))
        self.assertFalse(self.ok(BUY, at(7, 14, 0)))

    def test_exits_until_the_close(self):
        self.assertTrue(self.ok(SELL, at(7, 9, 30)))
        self.assertTrue(self.ok(SELL, at(7, 15, 50)))
        self.assertTrue(self.ok(SELL, at(7, 15, 59)))
        self.assertFalse(self.ok(SELL, at(7, 16, 0)))

    def test_no_orders_in_the_premarket_after_hours_or_overnight(self):
        for when in (at(7, 9, 0), at(7, 9, 29), at(7, 4, 0), at(7, 16, 30), at(7, 20, 0),
                     at(6, 21, 0), at(7, 21, 0), at(8, 2, 0), at(8, 3, 59)):
            for order in (BUY, SELL):
                self.assertFalse(self.ok(order, when), (order["side"], when))

    def test_no_orders_on_weekends(self):
        self.assertFalse(self.ok(SELL, at(5, 10, 0)))   # Saturday
        self.assertFalse(self.ok(SELL, at(6, 10, 0)))   # Sunday

    def test_only_regular_hours_orders(self):
        self.assertTrue(self.ok(BUY, at(7, 9, 40), "regular_hours"))
        for session in ("extended_hours", "all_day_hours", "overnight"):
            self.assertFalse(self.ok(BUY, at(7, 9, 40), session), session)
            self.assertFalse(self.ok(SELL, at(7, 12, 0), session), session)

    def test_any_time_zone(self):
        from zoneinfo import ZoneInfo
        pacific = at(7, 9, 40).astimezone(ZoneInfo("America/Los_Angeles"))  # 6:40 PT
        self.assertTrue(self.ok(BUY, pacific))


class HookWindow(unittest.TestCase):
    def decide(self, now, **args):
        event = {"tool_name": "mcp__robinhood-trading__place_equity_order",
                 "tool_input": {"account_number": "X", "symbol": "NKE", "side": "buy", "type": "limit",
                                "quantity": "1", "limit_price": "34", **args}}
        rec = {"date": now.date().isoformat(), "total_value": 1000, "start_value": 1000}
        with mock.patch.object(guardrails, "now_et", lambda: now), \
                mock.patch.object(guardrails, "load", template_guardrails), \
                mock.patch.object(hook, "account_value", lambda a: 1000), \
                mock.patch.object(hook, "account_record", lambda a: rec), \
                mock.patch.object(hook, "ledger_today", lambda: []), \
                mock.patch.object(hook.exits, "has_entry_plan", lambda s, path=None: True):
            buf = io.StringIO()
            with redirect_stdout(buf):
                hook.pre(event)
        return json.loads(buf.getvalue())["hookSpecificOutput"]

    def test_hook_refuses_the_overnight_session(self):
        d = self.decide(at(6, 22, 0))
        self.assertEqual(d["permissionDecision"], "deny")
        self.assertIn("outside the trading window", d["permissionDecisionReason"])

    def test_hook_refuses_all_day_hours_even_in_the_window(self):
        d = self.decide(at(7, 9, 40), market_hours="all_day_hours")
        self.assertEqual(d["permissionDecision"], "deny")
        self.assertIn("all_day_hours", d["permissionDecisionReason"])

    def test_hook_allows_an_entry_in_the_window(self):
        self.assertEqual(self.decide(at(7, 9, 40))["permissionDecision"], "allow")


class PaperWindow(unittest.TestCase):
    def test_paper_refuses_outside_the_window(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "paper.json"
            paper.start(1500, path, now="2026-12-07T06:00:00")
            with mock.patch.object(guardrails, "now_et", lambda: at(7, 4, 30)):
                res = paper.order("NKE", "buy", 1, "limit", 34, None, {}, path=path, cfg=template_guardrails(),
                                  has_plan=lambda s: True, now="2026-12-07T01:30:00")
        self.assertIn("outside the trading window", res["refused"])


if __name__ == "__main__":
    unittest.main()
