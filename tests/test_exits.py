import tempfile
import unittest
from pathlib import Path

from fineprint import exits


def add(path, symbol="NKE", price=34, stop=25.5, hold=20, earnings="sell_before"):
    return exits.add_hold(symbol, price, stop, hold, earnings, "[fine-print] x", path)


class Plans(unittest.TestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp()) / "plans.json"

    def test_add_close_cycle(self):
        add(self.path, "arm")
        self.assertTrue(exits.has_entry_plan("ARM", self.path))
        with self.assertRaises(ValueError):  # one open plan per symbol
            add(self.path, "ARM")
        exits.close("ARM", "held 20 sessions", self.path)
        self.assertFalse(exits.has_entry_plan("ARM", self.path))
        with self.assertRaises(ValueError):
            exits.close("ARM", "again", self.path)

    def test_validation(self):
        for bad in ({"stop": 35}, {"stop": 0}, {"hold": 0}, {"earnings": "maybe"}):
            with self.assertRaises(ValueError):
                add(self.path, **bad)

    def test_a_stop_only_goes_up(self):
        add(self.path)
        p = exits.raise_stop("nke", 30, self.path)
        self.assertEqual((p["stop"], p["initial_stop"]), (30, 25.5))
        with self.assertRaises(ValueError):
            exits.raise_stop("NKE", 29, self.path)
        self.assertEqual(exits.raise_stop("NKE", 32, self.path)["initial_stop"], 25.5)
        with self.assertRaises(ValueError):
            exits.raise_stop("ARM", 300, self.path)


class HookRequiresPlan(unittest.TestCase):
    def setUp(self):
        from unittest import mock
        self.path = Path(tempfile.mkdtemp()) / "plans.json"
        patcher = mock.patch.object(exits, "PLANS", self.path)
        patcher.start()
        self.addCleanup(patcher.stop)
        from fineprint import hook
        self.has_entry_plan = exits.has_entry_plan
        mock.patch.object(exits, "has_entry_plan", lambda s, path=None: self.has_entry_plan(s, self.path)).start()
        self.value = 115.22
        mock.patch.object(hook, "account_value", lambda acct: self.value).start()
        mock.patch.object(hook, "ledger_today", lambda: []).start()  # isolate from today's real orders
        from fineprint import guardrails
        from tests import template_guardrails
        mock.patch.object(guardrails, "load", template_guardrails).start()
        self.addCleanup(mock.patch.stopall)

    def decide(self, side):
        import io, json
        from contextlib import redirect_stdout
        from fineprint import hook
        event = {"tool_name": "mcp__robinhood-trading__place_equity_order",
                 "tool_input": {"account_number": "X", "symbol": "NKE", "side": side, "type": "limit",
                                "quantity": "1", "limit_price": "34"}}
        buf = io.StringIO()
        with redirect_stdout(buf):
            hook.pre(event)
        return json.loads(buf.getvalue())["hookSpecificOutput"]

    def test_entry_without_plan_denied(self):
        out = self.decide("buy")
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn("no exit plan", out["permissionDecisionReason"])

    def test_entry_with_plan_allowed(self):
        add(self.path)
        self.assertEqual(self.decide("buy")["permissionDecision"], "allow")

    def test_entry_without_account_value_denied(self):
        add(self.path)
        self.value = None
        out = self.decide("buy")
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn("get_portfolio", out["permissionDecisionReason"])

    def test_exit_needs_no_plan(self):
        self.assertEqual(self.decide("sell")["permissionDecision"], "allow")

    def test_exit_needs_no_account_value(self):
        self.value = None
        self.assertEqual(self.decide("sell")["permissionDecision"], "allow")


if __name__ == "__main__":
    unittest.main()
