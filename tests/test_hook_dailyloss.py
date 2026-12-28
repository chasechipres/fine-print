import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date
from pathlib import Path
from unittest import mock

from fineprint import guardrails, hook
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

    def test_keeps_the_first_quote_answer_as_it_came_and_no_other(self):
        f = Path(tempfile.mkdtemp()) / "logs" / "quote_sample.jsonl"
        with mock.patch.object(hook, "QUOTE_SAMPLE", f), mock.patch.object(hook.paths, "ready", lambda p: True):
            for sym in ("NKE", "MU"):
                hook.post({"tool_name": "mcp__robinhood-trading__get_equity_quotes", "tool_input": {"symbols": [sym]},
                           "tool_response": [{"type": "text", "text": sym}]})
        [row] = f.read_text().splitlines()
        self.assertEqual((json.loads(row)["asked"], json.loads(row)["answer"]), ({"symbols": ["NKE"]}, [{"type": "text", "text": "NKE"}]))

    def test_the_deciding_agents_can_run_only_what_they_need(self):
        def denied(agent, tool="Bash", **args):
            buf = io.StringIO()
            with redirect_stdout(buf):
                hook.agent({"agent_type": agent, "tool_name": tool, "tool_input": args})
            return bool(buf.getvalue())
        for ok in ("uv run fp facts", "cd /home/x/fine-print && uv run fp facts 2026-12-28/XYZ 2026-12-28/BRK.B 2>&1",
                   "uv run fp news --text 'https://a.com/x?b=1&c=2' --from 20000", 'uv run fp news --text "https://a.com/?b=1&c=2"',
                   "uv run fp decide --second <<'EOF'\n[{\"why\": \"it's up; $5 | more\"}]\nEOF\n"):
            self.assertFalse(denied("decider", command=ok), ok)
        for bad in ("cat private/logs/answers.jsonl", "uv run fp read show XYZ", "uv run fp summary", "uv run fp news XYZ",
                    "uv run fp facts; cat private/logs/answers.jsonl", "uv run fp facts $(cat private/logs/answers.jsonl)",
                    'uv run fp facts "$(cat x)"', "uv run fp facts\ncat private/logs/answers.jsonl", "uv run fp facts > /tmp/x",
                    "uv run fp decide <<'EOF'\n[]\nEOF\ncat private/logs/answers.jsonl", "curl https://a.com", ""):
            for agent in ("decider", "second-opinion"):
                self.assertTrue(denied(agent, command=bad), bad)
            self.assertFalse(denied("reader", command=bad))
            self.assertFalse(denied(None, command=bad))
        self.assertTrue(denied("decider", "Read", file_path="/x/fine-print/private/logs/answers.jsonl"))
        for f in ("/x/fine-print/.claude/agents/decider.md", "/home/x/.claude/projects/p/s/tool-results/a.txt"):
            self.assertFalse(denied("second-opinion", "Read", file_path=f))

    def test_exit_still_allowed_when_down(self):
        self.assertEqual(self.decide("sell", 1000, 500)["permissionDecision"], "allow")
