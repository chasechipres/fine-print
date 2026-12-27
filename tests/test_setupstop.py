import unittest
from unittest import mock

from fineprint import graveyard, record, setupstop

START = "2026-12-01T07:00:00"
CFG = {"limits": {"max_setup_drawdown_pct": 15}}


def trade(symbol, time, tag="fine-print", paper=True):
    return {"time": time, "symbol": symbol, "action": "trade", "thesis": f"[{tag}] news", "paper": paper}


def exit_(symbol, time, pnl, paper=True):
    return {"time": time, "symbol": symbol, "action": "exit", "pnl": pnl, "thesis": "", "paper": paper}


def journal(*pnls, tag="fine-print", day=2):
    out = []
    for i, pnl in enumerate(pnls):
        t = f"2026-12-{day + i:02d}T09:40:00"
        out += [trade(f"S{i}", t, tag), exit_(f"S{i}", t.replace("09:40", "15:50"), pnl)]
    return out


class Drawdown(unittest.TestCase):
    def test_drawdown_is_from_the_best_running_total_in_pct_of_the_start(self):
        dd = setupstop.drawdown("fine-print", journal(200, -300, -400, 100), 10_000, START)
        self.assertEqual((dd["trades"], dd["pnl"], dd["drawdown_usd"], dd["drawdown_pct"]), (4, -400, 600, 6.0))

    def test_only_paper_exits_of_that_setup_since_the_start_count(self):
        j = journal(-500) + journal(-900, tag="trial", day=10)
        j += [trade("OLD", "2026-11-20T09:40:00"), exit_("OLD", "2026-11-20T15:50:00", -2000)]  # before the start
        j += [trade("LIVE", "2026-12-20T09:40:00", paper=False), exit_("LIVE", "2026-12-20T15:50:00", -2000, False)]
        dd = setupstop.drawdown("fine-print", j, 10_000, START)
        self.assertEqual((dd["trades"], dd["drawdown_usd"]), (1, 500))

    def test_entry_setups_come_from_the_open_entry_plan(self):
        plans = [{"symbol": "NVDA", "status": "open", "thesis": "[fine-print] [trial] guidance raise"},
                 {"symbol": "AMD", "status": "open", "thesis": "no tag"}]
        self.assertEqual(setupstop.entry_setups("nvda", plans), ["fine-print", "trial"])
        self.assertEqual(setupstop.entry_setups("AMD", plans), [])


class Limit(unittest.TestCase):
    def test_a_recorded_test_drawdown_wins_over_the_fallback(self):
        cfg = {**CFG, "setup_test_drawdown": {"fine-print": 8.5}}
        self.assertEqual(setupstop.limit(cfg, "fine-print")[0], 8.5)
        self.assertEqual(setupstop.limit({**CFG, "setup_test_drawdown": {"drift": 6.0}}, "fine-print")[0], 6.0)  # its old name
        self.assertEqual(setupstop.limit(cfg, "trial")[0], 15)
        self.assertEqual(setupstop.limit({"limits": {}}, "fine-print")[0], setupstop.DEFAULT_PCT)


class Check(unittest.TestCase):
    def check(self, j, rows=(), cfg=None):
        return setupstop.check(["fine-print"], cfg or {**CFG, "setup_test_drawdown": {"fine-print": 6.0}}, j, list(rows),
                               10_000, START)

    def test_the_tests_worst_is_allowed_deeper_is_not(self):
        self.assertTrue(self.check(journal(-600))[0])  # 6.0%: as deep as the test, not deeper
        ok, reason, retire = self.check(journal(-601))
        self.assertFalse(ok)
        self.assertIn("setup drawdown stop: fine-print retired", reason)
        self.assertEqual((retire["setup"], retire["kind"], retire["rule"]), ("fine-print", "retired", "setup drawdown stop"))

    def test_a_buried_setup_stays_stopped_and_isnt_buried_twice(self):
        rows = [{"time": "2026-12-05T10:00:00", "setup": "fine-print", "kind": "retired", "rule": "setup drawdown stop",
                 "reason": "deeper than 6%"}]
        ok, reason, retire = self.check([], rows)
        self.assertFalse(ok)
        self.assertIn("fp graveyard revive fine-print", reason)
        self.assertIsNone(retire)

    def test_a_revive_counts_the_drawdown_from_then(self):
        rows = [{"time": "2026-12-05T10:00:00", "setup": "fine-print", "kind": "retired", "rule": "r", "reason": "x"},
                {"time": "2026-12-06T08:00:00", "setup": "fine-print", "kind": "revived", "rule": "owner", "reason": "y"}]
        self.assertTrue(self.check(journal(-900), rows)[0])  # the loss was on Dec 2, before the revive
        self.assertFalse(self.check(journal(-900, day=7), rows)[0])

    def test_zero_turns_the_fallback_off(self):
        self.assertTrue(self.check(journal(-5000), cfg={"limits": {"max_setup_drawdown_pct": 0}})[0])

    def test_check_symbol_writes_the_retired_row_once_it_trips(self):
        state = {"starting_cash": 10_000, "started": START}
        cfg = {**CFG, "setup_test_drawdown": {"fine-print": 6.0}}
        with mock.patch.object(setupstop, "entry_setups", lambda s: ["fine-print"]), \
                mock.patch.object(record, "load", lambda: journal(-700)), \
                mock.patch.object(graveyard, "load", lambda: []), \
                mock.patch.object(graveyard, "add") as add:
            ok, reason = setupstop.check_symbol("NVDA", state, cfg, "2026-12-08T09:40:00")
        self.assertFalse(ok)
        add.assert_called_once()
        self.assertEqual(add.call_args.args[:3], ("fine-print", "retired", "setup drawdown stop"))

    def test_check_symbol_passes_untagged_entries(self):
        with mock.patch.object(setupstop, "entry_setups", lambda s: []):
            self.assertEqual(setupstop.check_symbol("NVDA", {}, CFG, "now"), (True, "ok"))


if __name__ == "__main__":
    unittest.main()
