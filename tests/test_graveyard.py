import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from fineprint import graveyard


class Graveyard(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.log = Path(self.dir.name) / "graveyard.jsonl"

    def tearDown(self):
        self.dir.cleanup()

    def add(self, setup="gap fill", kind="rejected", when="2026-12-18T17:00:00", **kw):
        return graveyard.add(setup, kind, kw.get("rule", "weekly review"), kw.get("reason", "no edge after 20"),
                             kw.get("evidence"), log=self.log, now=datetime.fromisoformat(when))

    def test_names_ignore_brackets_and_case(self):
        self.assertEqual(graveyard.name(" [Fine-print] "), "fine-print")
        with self.assertRaises(ValueError):
            graveyard.name("rm -rf /")

    def test_a_row_under_the_strategys_old_name_still_buries_it(self):
        self.log.write_text('{"time": "2026-12-29T16:20:00", "setup": "drift", "kind": "retired", "rule": "r", "reason": "x"}\n')
        self.assertTrue(graveyard.check("fine-print", graveyard.load(self.log))["buried"])
        self.assertTrue(graveyard.check("[drift]", graveyard.load(self.log))["buried"])

    def test_add_logs_the_rule_reason_and_evidence(self):
        row = self.add(evidence="22 entries, 7 wins, -0.3R")
        self.assertEqual((row["setup"], row["kind"], row["rule"]), ("gap fill", "rejected", "weekly review"))
        self.assertEqual(row["evidence"], "22 entries, 7 wins, -0.3R")
        self.assertEqual(graveyard.load(self.log), [row])

    def test_check_finds_a_buried_idea_and_its_history(self):
        self.add()
        c = graveyard.check("Gap Fill", graveyard.load(self.log))
        self.assertTrue(c["buried"])
        self.assertEqual(c["status"], "rejected")
        self.assertEqual(len(c["history"]), 1)
        self.assertFalse(graveyard.check("round numbers", graveyard.load(self.log))["buried"])

    def test_burying_twice_is_refused_the_first_reason_stands(self):
        self.add()
        with self.assertRaises(ValueError):
            self.add(reason="another reason")

    def test_add_needs_a_known_kind_rule_and_reason(self):
        with self.assertRaises(ValueError):
            self.add(kind="revived")
        with self.assertRaises(ValueError):
            self.add(reason=" ")

    def test_revive_unburies_and_records_when(self):
        self.add("fine-print", "retired", rule="setup drawdown stop")
        with self.assertRaises(ValueError):
            graveyard.revive("fine-print", "", log=self.log)
        graveyard.revive("fine-print", "new test of 120 trades", log=self.log,
                         now=datetime.fromisoformat("2026-12-21T08:00:00"))
        rows = graveyard.load(self.log)
        self.assertIsNone(graveyard.buried("fine-print", rows))
        self.assertEqual(graveyard.revived_at("fine-print", rows), "2026-12-21T08:00:00")
        with self.assertRaises(ValueError):
            graveyard.revive("fine-print", "again", log=self.log)
        self.add("fine-print", "retired", when="2026-12-28T08:00:00")  # can be buried again after a revive
        self.assertEqual(graveyard.summary(graveyard.load(self.log))["rows"][0]["burials"], 2)

    def test_summary_counts_buried_setups(self):
        self.add("gap fill")
        self.add("round numbers", when="2026-12-19T17:00:00")
        graveyard.revive("round numbers", "tested again", log=self.log)
        s = graveyard.summary(graveyard.load(self.log))
        self.assertEqual((s["setups"], s["buried"]), (2, 1))


if __name__ == "__main__":
    unittest.main()
