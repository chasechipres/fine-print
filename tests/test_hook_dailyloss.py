import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

from fineprint import guardrails, hook, paper
from tests import template_guardrails


class HookDailyLoss(unittest.TestCase):
    def decide(self, side, start, now):
        rec = {"date": date.today().isoformat(), "total_value": now, "start_value": start}
        event = {"tool_name": "mcp__robinhood-trading__place_equity_order",
                 "tool_input": {"account_number": "X", "symbol": "NKE", "side": side, "type": "limit",
                                "quantity": "1", "limit_price": "34"}}
        with mock.patch.object(guardrails, "load", template_guardrails), \
                mock.patch.object(hook, "account_value", lambda a: now), \
                mock.patch.object(hook, "account_record", lambda a: rec), \
                mock.patch.object(hook, "ledger_today", lambda: []), \
                mock.patch.object(hook.exits, "has_entry_plan", lambda s, path=None: True):
            buf = io.StringIO()
            with redirect_stdout(buf):
                hook.pre(event)
        return json.loads(buf.getvalue())["hookSpecificOutput"]

    def test_entry_allowed_under_the_loss_limit(self):
        self.assertEqual(self.decide("buy", 1000, 900)["permissionDecision"], "allow")

    def test_entry_denied_at_the_loss_limit(self):
        out = self.decide("buy", 1000, 800)
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn("daily loss stop", out["permissionDecisionReason"])

    def test_records_every_quote_it_can_read_and_forgets_the_old_ones(self):
        f = Path(tempfile.mkdtemp()) / "quotes.json"
        t = datetime(2026, 12, 29, 15, 10, tzinfo=guardrails.ET)
        row = lambda s, bid, ask: {"symbol": s, "bid_price": bid, "ask_price": ask, "last_trade_price": "1"}
        with mock.patch.object(paper, "QUOTES", f), mock.patch.object(guardrails, "now_et", lambda: t):
            for rows in ([{"quote": row("nke", "62.10", "62.14")}, row("MU", "90", "89")], [row("KO", None, "1"), row("PEP", 140, 140.1)],
                         "no quotes"):
                hook.post({"tool_name": "mcp__robinhood-trading__get_equity_quotes", "tool_input": {},
                           "tool_response": [{"type": "text", "text": json.dumps({"data": {"results": rows}})}]})
            self.assertEqual(paper.quotes(t), {"NKE": (62.1, 62.14), "PEP": (140.0, 140.1)})
            paper.record_quotes({"PEP": (141.0, 141.1)}, t + timedelta(minutes=2))
            self.assertEqual(paper.quotes(t + timedelta(minutes=3)), {"PEP": (141.0, 141.1)})
            paper.record_quotes({"KO": (70.0, 70.1)}, t + timedelta(minutes=9))
            self.assertEqual(list(json.loads(f.read_text())), ["KO"])

    def test_exit_still_allowed_when_down(self):
        self.assertEqual(self.decide("sell", 1000, 500)["permissionDecision"], "allow")
