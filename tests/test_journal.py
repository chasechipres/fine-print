import argparse
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import fineprint
from fineprint import check_source

SAVED = "read:2026-12-02/ORCL"


def load(rid):
    if rid != "2026-12-02/ORCL":
        raise ValueError(f"no read {rid}")
    return {"id": rid, "ticker": "ORCL"}


class CheckSource(unittest.TestCase):
    def check(self, action, source, symbol="orcl"):
        check_source(action, source, symbol, load)

    def test_saved_read_passes(self):
        self.check("trade", SAVED)
        self.check("skip", SAVED)

    def test_read_must_be_on_the_same_ticker(self):
        with self.assertRaisesRegex(ValueError, "a read on ORCL, not NVDA"):
            self.check("trade", SAVED, "NVDA")

    def test_unsaved_read_refused(self):
        with self.assertRaisesRegex(ValueError, "no read 2026-12-02/NVDA"):
            self.check("skip", "read:2026-12-02/NVDA")

    def test_decisions_need_a_read(self):
        for source in ("", "own research", "https://x.com/someone/status/1"):
            with self.assertRaisesRegex(ValueError, "must cite"):
                self.check("trade", source)

    def test_exits_may_omit_the_source(self):
        self.check("exit", "")


class TradeType(unittest.TestCase):
    def setUp(self):
        self.logs = Path(tempfile.mkdtemp())
        mock.patch.object(fineprint, "LOG_DIR", self.logs).start()
        mock.patch.object(fineprint, "check_source", lambda *a, **k: None).start()
        mock.patch.object(fineprint, "out", lambda *a, **k: None).start()
        self.addCleanup(mock.patch.stopall)

    def journal(self, action, type_=None):
        fineprint.cmd_journal(argparse.Namespace(symbol="nvda", action=action, thesis="t", confidence=0.6,
                                             source=SAVED, type=type_, pnl=None, pnl_pct=None))

    def test_trade_needs_type(self):
        with self.assertRaisesRegex(SystemExit, "--type"):
            self.journal("trade")
        self.assertFalse((self.logs / "journal.jsonl").exists())

    def test_trade_records_type(self):
        self.journal("trade", "spread")
        self.assertEqual(json.loads((self.logs / "journal.jsonl").read_text())["type"], "spread")

    def test_other_actions_skip_type(self):
        self.journal("skip")
        self.assertNotIn("type", json.loads((self.logs / "journal.jsonl").read_text()))


if __name__ == "__main__":
    unittest.main()
