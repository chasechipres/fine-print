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

    def test_reads_robinhoods_real_format_however_it_arrives(self):
        # the shape of a real answer (2026-12-22), with made-up numbers
        quote = {"symbol": "XYZ", "last_trade_price": "40.365000", "venue_last_trade_time": "2026-12-21T20:59:59.930652412Z",
                 "last_non_reg_trade_price": "41.000000", "adjusted_previous_close": "40.370000", "previous_close": "40.370000",
                 "bid_price": "40.900000", "venue_bid_time": "2026-12-22T13:59:47.304233554Z", "ask_price": "41.100000",
                 "venue_ask_time": "2026-12-22T13:59:47.304233554Z", "has_traded": True, "state": "active"}
        answer = {"data": {"results": [{"symbol": "XYZ", "quote": quote, "close": {"symbol": "XYZ", "date": "2026-12-21", "price": "40.37"}}]},
                  "guide": "Each entry in results pairs the live quote with the close."}
        text = json.dumps(answer)
        for resp in (text, answer, [{"type": "text", "text": text}], {"content": [{"type": "text", "text": text}]}):
            self.assertEqual(hook.quotes(hook._payload(resp)), {"XYZ": (40.9, 41.1)})

    def test_a_typed_quote_counts_only_while_the_hook_reads_none(self):
        tmp = Path(tempfile.mkdtemp())
        t = datetime(2026, 12, 29, 15, 10, tzinfo=guardrails.ET)
        def ask(answer):
            buf = io.StringIO()
            with redirect_stdout(buf):
                hook.post({"tool_name": "mcp__robinhood-trading__get_equity_quotes", "tool_input": {"symbols": ["XYZ"]}, "tool_response": answer})
            return buf.getvalue()
        with mock.patch.object(paper, "QUOTES", tmp / "quotes.json"), mock.patch.object(hook, "QUOTE_SAMPLE", tmp / "sample.jsonl"), \
                mock.patch.object(guardrails, "now_et", lambda: t):
            paper.record_quotes({"XYZ": (30.0, 30.1)}, t - timedelta(days=1))
            self.assertIn("--quote SYMBOL=BID,ASK", ask({"prices": [["XYZ", 40.9, 41.1]]}))
            self.assertEqual(json.loads((tmp / "sample.jsonl").read_text())["answer"], {"prices": [["XYZ", 40.9, 41.1]]})
            self.assertEqual(paper.quotes(t, typed=["xyz=40.9,41.1"]), {"XYZ": (40.9, 41.1)})
            for bad in ("XYZ=41.1,40.9", "XYZ=0,1", "XYZ"):
                with self.assertRaises(ValueError):
                    paper.quotes(t, typed=[bad])
            self.assertEqual(ask({"symbol": "XYZ", "bid_price": 41, "ask_price": 41.2}), "")
            self.assertEqual(paper.quotes(t, typed=["XYZ=1,2"]), {"XYZ": (41.0, 41.2)})
            self.assertEqual(paper.quotes(t + timedelta(minutes=9), typed=["XYZ=1,2"]), {})  # get a new one
            self.assertEqual(ask("busy, try again"), "")  # it has read one today: that's not the format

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
        self.assertTrue(denied("second-opinion", command="cat .claude/agents/decider.md"))
        self.assertTrue(denied("decider", "Read", file_path="/x/fine-print/private/logs/answers.jsonl"))
        for f in ("/x/fine-print/.claude/agents/decider.md", "/home/x/.claude/projects/p/s/tool-results/a.txt"):
            self.assertFalse(denied("second-opinion", "Read", file_path=f))
        buf = io.StringIO()
        with redirect_stdout(buf):
            hook.agent({"agent_type": "second-opinion", "tool_name": "Bash", "tool_input": {"command": "cat .claude/agents/decider.md"}})
        self.assertIn("decider.md`, open with the Read tool", buf.getvalue())  # so a refusal doesn't end the job

    def test_exit_still_allowed_when_down(self):
        self.assertEqual(self.decide("sell", 1000, 500)["permissionDecision"], "allow")
