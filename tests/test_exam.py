import hashlib
import json
import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from fineprint import exam, news, reads, strategy
from tests.test_reads import form

DOC = "ORCL raises FY guidance to $1.2B. An order worth $40 million."


class Exam(unittest.TestCase):
    def setUp(self):
        d = Path(tempfile.mkdtemp())
        self.at = strategy.Places(d / "logs", d / "reads", d / "plans.json", d / "journal.jsonl", d / "paper.json")
        self.folder, self.sources = d / "exam", d / "sources"
        env = mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": ""})
        env.start()
        self.addCleanup(env.stop)

    def case(self, sym="ORCL", checked=True, **kw):
        check = lambda f: news.check(f, lambda url, h, timeout=20: DOC.encode(), self.sources)
        read = reads.save(form(ticker=sym, sources=["https://a.com"], **kw), date(2026, 12, 8), self.at.reads, check=check)
        strategy._append("facts", [{"read": read["id"], "revision": 0, "news": {"x": 1}}], self.at)
        exam.add(read["id"], self.folder, self.at, self.sources)
        f = self.folder / f"2026-12-08-{sym}.json"
        f.write_text(json.dumps({**json.loads(f.read_text()), "checked": checked}))
        return read

    def test_freezes_a_read_with_its_documents(self):
        read = self.case()
        got = json.loads((self.folder / "2026-12-08-ORCL.json").read_text())
        self.assertEqual(got["documents"], [{"url": "https://a.com", "text": DOC}])
        self.assertEqual((got["answers"]["guidance_change_pct"], got["facts"]["news"]), (8.0, {"x": 1}))
        with self.assertRaisesRegex(ValueError, "there already"):
            exam.add(read["id"], self.folder, self.at, self.sources)
        (self.sources / f"{hashlib.sha256(DOC.encode()).hexdigest()[:16]}.txt.gz").unlink()
        (self.folder / "2026-12-08-ORCL.json").unlink()
        with self.assertRaisesRegex(ValueError, "isn't on this machine"):
            exam.add(read["id"], self.folder, self.at, self.sources)

    def test_scores_the_reader_and_asks_the_decider_twice(self):
        self.case()
        self.case("MU")
        self.case("NKE", checked=False)
        chances, asked = iter([0.55, 0.45, 0.6, 0.58]), []

        def ask(agent, prompt, minutes, session, title=""):
            asked.append(agent)
            if agent == "decider":
                p = next(chances)
                return None, f'Here: [{{"verdict": "{"buy" if p > 0.5 else "pass"}", "p_beats_spy": {p}}}] done'
            words = prompt.split()
            self.assertIn(DOC, Path(next(w for w in words if "document-0" in w).rstrip(",:.")).read_text())
            wrong = {"guidance_change_pct": 9.0} if "about MU" in prompt else {"guidance_change_pct": 8.1}  # close enough
            Path(next(w for w in words if w.endswith("form.json"))).write_text(json.dumps(form(**wrong)))
            return None, ""
        with mock.patch.object(exam, "AT_ONCE", 1):
            got = exam.take(self.folder, ask)
        self.assertEqual((got["cases"], got["not_checked_yet"], asked.count("reader")), (2, 1, 2))
        self.assertEqual(got["reader"]["right"]["guidance_change_pct"], "1 of 2")
        self.assertEqual(got["reader"]["right"]["timing"], "2 of 2")
        self.assertEqual(got["reader"]["wrong"], [{"read": "2026-12-08/MU", "field": "guidance_change_pct", "right": 8.0, "got": 9.0}])
        self.assertEqual(got["decider"], {"answered_twice": 2, "same_verdict": 1, "chance_apart": 0.06, "changed_its_mind": ["2026-12-08/MU"]})

    def test_an_agent_that_says_nothing_counts_as_no_answer(self):
        self.case()
        got = exam.take(self.folder, lambda *a, **k: ("stopped after 35 minutes", ""))
        self.assertEqual((got["reader"]["filled_in"], got["decider"]["answered_twice"], got["decider"]["chance_apart"]), (0, 0, None))

    def test_needs_checked_cases_and_never_bills_an_api_key(self):
        self.case(checked=False)
        with self.assertRaisesRegex(ValueError, "no checked cases"):
            exam.take(self.folder, None)
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "x"}), self.assertRaisesRegex(ValueError, "instead of your plan"):
            exam.take(self.folder, None)

    def test_whats_the_same(self):
        self.assertTrue(exam.same("red_flags", ["b", "a"], ["a", "b"]))
        self.assertTrue(exam.same("dollar_size_usd", 40.2e6, 40e6))
        for field, got, right in (("dollar_size_usd", None, 40e6), ("is_new", 1, False), ("timing", "scheduled", "surprise")):
            self.assertFalse(exam.same(field, got, right), field)


if __name__ == "__main__":
    unittest.main()
