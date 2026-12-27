"""The owner's own stocks, with made-up symbols: what's skipped, until when, and what the list admits it doesn't know."""
import contextlib
import io
import json
import shutil
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest import mock

import fineprint
from fineprint import guardrails, hook, mine, washlog
from tests import template_guardrails

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=guardrails.ET)  # a Tuesday


def when(day, hour=11):
    return datetime.fromisoformat(f"{day}T{hour}:00").replace(tzinfo=guardrails.ET).isoformat()


def trade(sym, day, side="sell", **kw):
    return {"id": f"{side}-{sym}-{day}", "at": when(day), "side": side, "symbol": sym, "of": None, "account": "taxable",
            "result": "unknown", "none_left": True, **kw}


class Mine(unittest.TestCase):
    def setUp(self):
        self.logs = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.logs)
        self.path = self.logs / mine.LOG.name

    def save(self, *trades, held=None, as_of="2026-12-01", now=NOW, **kw):
        whole = {"list": {"as_of": when(as_of), "held": [{"symbol": s, "of": of} for s, of in held]}} if held is not None else {}
        return mine.save({"through": now.isoformat(), "trades": list(trades), **whole, **kw}, now, self.path)

    def why(self, sym, day=NOW.date()):
        return mine.why(sym, day, self.logs)

    def warnings(self, day=NOW.date()):
        return mine.state(day, self.logs)["warnings"]

    def test_held_stocks_their_funds_and_the_other_share_class(self):
        self.save(held=[("AAA", None), ("BBBL", "BBB"), ("FOX", None), ("TSLL", "TSLA")])
        self.assertEqual(self.why("aaa"), "you hold it")
        self.assertEqual(self.why("BBB"), "you hold it (BBBL)")
        self.assertEqual(self.why("FOXA"), "you hold it (FOX)")
        self.assertEqual(self.why("BBBS"), None)  # a fund nobody listed: the finder leaves funds out
        self.assertEqual(self.why("TSLQ"), "you hold it (TSLL)")  # a listed one is the stock behind it
        self.assertIsNone(self.why("CCC"))

    def test_a_sale_counts_30_days_and_ends_by_itself(self):
        self.save(trade("AAAL", "2026-12-04", of="AAA"), held=[])
        self.assertEqual(self.why("AAA"), "you sold it on 2026-12-04, so not before 2027-01-04 (AAAL)")
        self.assertEqual(mine.state(NOW.date(), self.logs)["until"], {"AAA": date(2027, 1, 3)})
        self.assertTrue(self.why("AAA", date(2027, 1, 3)))
        self.assertIsNone(self.why("AAA", date(2027, 1, 4)))

    def test_a_sale_from_before_the_list_still_counts(self):
        self.save(trade("AAA", "2026-11-20"), held=[("BBB", None)])
        self.assertTrue(self.why("AAA"))
        self.assertIsNone(self.why("AAA", date(2026, 12, 21)))

    def test_a_gain_or_an_ira_sale_starts_no_window(self):
        self.save(trade("AAA", "2026-12-04", result="gain"), trade("BBB", "2026-12-04", account="ira"), held=[])
        self.assertIsNone(self.why("AAA"))
        self.assertIsNone(self.why("BBB"))

    def test_trades_since_the_list_change_what_is_held(self):
        self.save(trade("CCC", "2026-12-03", "buy"), trade("AAA", "2026-12-04"), trade("BBB", "2026-12-04", none_left=False),
                  held=[("AAA", None), ("BBB", None)])
        later = date(2027, 1, 20)
        self.assertEqual([self.why(s, later) for s in ("AAA", "BBB", "CCC")], [None, "you hold it", "you hold it"])

    def test_not_knowing_whether_any_is_left_keeps_it_and_asks_once_it_matters(self):
        self.save(trade("AAA", "2026-12-04", none_left=None), held=[("AAA", None)])
        self.assertEqual(self.warnings(), [])
        self.assertEqual(self.why("AAA", date(2027, 1, 20)), "you hold it")
        self.assertTrue(any("AAA: sold on 2026-12-04" in w for w in self.warnings(date(2027, 1, 4))))
        self.save(trade("AAA", "2026-12-04"))  # the answer: sent again under the same id
        self.assertIsNone(self.why("AAA", date(2027, 1, 20)))

    def test_the_newest_list_wins(self):
        self.save(held=[("AAA", None)])
        self.save(trade("CCC", "2026-12-03", "buy"), held=[("BBB", None)], as_of="2026-12-05")
        self.assertEqual([self.why(s) for s in ("AAA", "BBB", "CCC")], [None, "you hold it", None])

    def test_sending_the_same_mail_again_adds_nothing(self):
        t = trade("AAA", "2026-12-04")
        self.assertEqual(self.save(t, held=[])["new_trades"], 1)
        self.assertEqual(self.save(t)["new_trades"], 0)

    def test_refuses_amounts_and_guesses(self):
        ok = trade("AAA", "2026-12-04")
        for bad in ({**ok, "amount": 5}, {k: v for k, v in ok.items() if k != "of"}, {**ok, "at": "2026-12-04"}, {**ok, "side": "short"},
                    {**ok, "result": "maybe"}, {**ok, "id": " "}, {**ok, "symbol": "../x"}, {**ok, "symbol": "TSLL"}):
            with self.assertRaises(ValueError):
                self.save(bad)
        for form in ({}, {"through": when("2026-12-20")}, {"through": NOW.isoformat(), "cash": 1},
                     {"through": NOW.isoformat(), "list": {"as_of": NOW.isoformat(), "held": [{"symbol": "AAA", "of": None, "shares": 3}]}}):
            with self.assertRaises(ValueError):
                mine.save(form, NOW, self.path)
        self.assertFalse(self.path.exists())  # all of it or nothing

    def test_says_when_the_list_is_missing_old_or_short(self):
        self.assertIn("no list of what you hold", self.warnings()[0])
        self.save(held=[("AAA", None)], as_of="2026-12-07", problems=["a trade on 2026-12-02 with no order mail"])
        self.assertEqual(self.warnings(), ["a trade on 2026-12-02 with no order mail"])
        self.assertEqual(len(self.warnings(date(2026, 12, 9))), 1)  # read yesterday: fine
        self.assertIn("last read on 2026-12-08", self.warnings(date(2026, 12, 10))[0])
        self.assertTrue(any("days old" in w for w in self.warnings(date(2027, 2, 1))))
        self.assertEqual(self.why("AAA", date(2027, 2, 1)), "you hold it")  # the last good list stays in use

    def test_a_damaged_line_is_said_and_the_rest_counts(self):
        self.save(held=[("AAA", None)])
        with self.path.open("a") as f:
            f.write('{"kind": "tr\n{"kind": "trade", "id": "x"}\n')
        self.assertEqual(self.why("AAA"), "you hold it")
        self.assertIn("2 line(s)", self.warnings()[0])

    def test_the_bots_own_losing_sale_counts_too(self):
        washlog.add("AAA", 12.5, "2026-12-04", path=self.logs / washlog.LOG.name)
        self.assertEqual(self.why("AAA"), "the bot sold it at a loss on 2026-12-04, so not before 2027-01-04")
        self.assertIsNone(self.why("AAA", date(2027, 1, 4)))

    def test_the_command_saves_and_shows(self):
        form = {"through": NOW.isoformat(), "list": {"as_of": NOW.isoformat(), "held": [{"symbol": "AAA", "of": None}]}}
        real = mine.state
        with mock.patch("sys.argv", ["fp", "mine", "save"]), mock.patch("sys.stdin", io.StringIO(json.dumps(form))), \
                mock.patch.object(mine.save, "__defaults__", (self.path,)), \
                mock.patch.object(mine, "state", lambda day: real(day, self.logs)), \
                mock.patch.object(guardrails, "now_et", lambda: NOW), contextlib.redirect_stdout(io.StringIO()) as printed:
            fineprint.main()
        self.assertEqual(json.loads(printed.getvalue())["skip"], {"AAA": "you hold it"})

    def test_the_hook_refuses_a_buy_and_lets_a_sale_through(self):
        def pre(side):
            args = {"account_number": "X", "symbol": "AAA", "side": side, "type": "limit", "quantity": "1", "limit_price": "10"}
            with mock.patch.object(hook.paper, "active", lambda: False), mock.patch.object(guardrails, "load", template_guardrails), \
                    mock.patch.object(guardrails, "window", lambda *a: (True, "")), mock.patch.object(hook, "ledger_today", list), \
                    mock.patch.object(hook, "account_value", lambda a: 1000.0), \
                    mock.patch.object(mine, "why", lambda sym, day: "you hold it"), contextlib.redirect_stdout(io.StringIO()) as printed:
                hook.pre({"tool_name": "mcp__robinhood-trading__place_equity_order", "tool_input": args})
            return json.loads(printed.getvalue())["hookSpecificOutput"]
        self.assertEqual(pre("buy")["permissionDecision"], "deny")
        self.assertIn("you hold it", pre("buy")["permissionDecisionReason"])
        self.assertEqual(pre("sell")["permissionDecision"], "allow")


if __name__ == "__main__":
    unittest.main()
