import json
import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from fineprint import reads


def form(**over) -> dict:
    """A good read."""
    base = {"ticker": "ORCL", "catalyst_type": "guidance", "is_new": True, "materiality": 4,
            "dollar_size_usd": None, "guidance_change_pct": 8.0, "guidance_before": "$1.1B", "timing": "surprise", "other_party": None, "quality": None, "gap_fits_news": "under",
            "red_flags": [], "quotes": ["Raises FY revenue guidance to $1.2B from $1.1B"],
            "sources": ["https://www.sec.gov/Archives/edgar/data/1/2/ex99.htm"], "confidence": 0.7,
            "challenge": {"verdict": "holds", "notes": "guidance was raised last quarter too, but by less"},
            "gap_pct": 6.5}
    return {**base, **over}


DAY = date(2026, 12, 2)


class Validate(unittest.TestCase):
    def test_good_form(self):
        self.assertEqual(reads.validate(form()), [])

    def test_missing_and_bad_fields(self):
        f = form()
        del f["sources"]
        self.assertEqual(reads.validate(f), ["missing field sources"])
        errs = reads.validate(form(materiality=6, gap_fits_news="huge", red_flags=["vibes"], confidence=True))
        self.assertEqual([e.split(":")[0] for e in errs], ["materiality", "gap_fits_news", "red_flags", "confidence"])

    def test_the_facts_the_deciders_need(self):
        self.assertEqual(reads.validate(form(dollar_size_usd=40e6, guidance_before=None, timing=None, other_party="US Army")), [])
        for field, bads in {"dollar_size_usd": (0, -3, "40M", True), "guidance_before": (1.1, " "), "timing": ("soon",),
                            "other_party": (["A"], "")}.items():
            for bad in bads:
                self.assertEqual([e.split(":")[0] for e in reads.validate(form(**{field: bad}))], [field], bad)

    def test_the_quote_check_is_saved_with_the_read_and_skipped_for_a_bad_form(self):
        check = mock.Mock(return_value={"unconfirmed": [{"quote": "q", "why": "w"}], "kept": {"u": "f"}})
        root = Path(tempfile.mkdtemp())
        self.assertRaises(ValueError, reads.save, form(materiality=9), DAY, root, check=check)
        check.assert_not_called()
        self.assertEqual(reads.save(form(), DAY, root, check=check)["unconfirmed"][0]["quote"], "q")

    def test_the_first_session_is_a_day_or_nothing(self):
        self.assertEqual(reads.validate(form(first_session="2026-12-01")) + reads.validate(form(first_session=None)), [])
        for bad in ("Tuesday", 20261201):
            self.assertIn("first_session", reads.validate(form(first_session=bad))[0])

    def test_ticker_characters(self):
        for ok in ("ORCL", "brk.b", "BF-B"):
            self.assertEqual(reads.validate(form(ticker=ok)), [], ok)
        for bad in ("..\\X", "../X", "..", "", "A B"):
            self.assertTrue(reads.validate(form(ticker=bad)), bad)
        with self.assertRaises(ValueError):
            reads.path_for("2026-12-02/..\\X")

    def test_not_an_object(self):
        self.assertEqual(reads.validate([form()]), ["the read must be a JSON object"])

    def test_a_catalyst_needs_quotes_and_sources(self):
        self.assertIn("quotes", reads.validate(form(quotes=[]))[0])
        self.assertEqual(reads.validate(form(catalyst_type="none_found", quotes=[], sources=[])), [])

    def test_an_older_reads_challenge_needs_a_verdict_and_notes(self):
        self.assertEqual(reads.validate(form(challenge=None)), [])
        self.assertTrue(reads.validate(form(challenge={"verdict": "holds", "notes": ""})))
        self.assertTrue(reads.validate(form(challenge={"verdict": "fine", "notes": "x"})))


class Store(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())

    def test_save_load_and_replace(self):
        rec = reads.save(form(ticker="orcl"), DAY, self.root, now="2026-12-02T09:10:00")
        self.assertEqual((rec["id"], rec["ticker"], rec["revision"]), ("2026-12-02/ORCL", "ORCL", 0))
        self.assertEqual(reads.load("2026-12-02/ORCL", self.root)["saved"], "2026-12-02T09:10:00")
        with self.assertRaisesRegex(ValueError, "--replace"):
            reads.save(form(), DAY, self.root)
        self.assertEqual(reads.save(form(materiality=5), DAY, self.root, replace=True)["revision"], 1)

    def test_the_newest_read_of_a_stock(self):
        for sym, day in (("ORCL", 2), ("ORCL", 4), ("CON", 3)):
            reads.save(form(ticker=sym), date(2026, 12, day), self.root)
        self.assertEqual((reads.latest("orcl", self.root), reads.latest("CON", self.root)), ("2026-12-04/ORCL", "2026-12-03/CON"))
        with self.assertRaisesRegex(ValueError, "no read of MU"):
            reads.latest("MU", self.root)

    def test_invalid_form_is_refused(self):
        with self.assertRaisesRegex(ValueError, "read refused"):
            reads.save(form(materiality=0), DAY, self.root)

    def test_bad_ids(self):
        for rid in ("ORCL", "2026-12-02/orcl", "2026-13-02/ORCL", "2026-12-02/../X"):
            with self.assertRaises(ValueError):
                reads.path_for(rid, self.root)
        with self.assertRaisesRegex(ValueError, "no read"):
            reads.load("2026-12-02/NVDA", self.root)

    def test_windows_device_names_get_an_underscore(self):
        for sym in ("CON", "PRN", "AUX", "NUL", "COM1", "COM9", "LPT1", "LPT9"):
            self.assertEqual(reads.path_for(f"2026-12-07/{sym}", self.root).name, f"{sym}_.json")
        self.assertEqual(reads.path_for("2026-12-07/CON.A", self.root).name, "CON_.A.json")
        for sym in ("CONN", "COM", "COM10", "LPT0", "ICON", "NULL", "ORCL", "BRK.B"):
            self.assertEqual(reads.path_for(f"2026-12-07/{sym}", self.root).name, f"{sym}.json")

    def test_device_name_read_keeps_its_id(self):
        rec = reads.save(form(ticker="con"), DAY, self.root)
        self.assertEqual((rec["id"], rec["ticker"]), ("2026-12-02/CON", "CON"))
        self.assertEqual([f.name for f in (self.root / "2026-12-02").iterdir()], ["CON_.json"])
        self.assertEqual(reads.load("2026-12-02/CON", self.root)["id"], "2026-12-02/CON")
        self.assertEqual([r["id"] for r in reads.all_reads(self.root)], ["2026-12-02/CON"])
        with self.assertRaisesRegex(ValueError, "--replace"):
            reads.save(form(ticker="CON"), DAY, self.root)
        self.assertEqual(reads.save(form(ticker="CON"), DAY, self.root, replace=True)["revision"], 1)

    def test_missing_device_name_read_is_not_the_device(self):
        # On Windows CON.json opens the console; it must not count as a saved read.
        with self.assertRaisesRegex(ValueError, "no read"):
            reads.load("2026-12-02/CON", self.root)

    @unittest.skipIf(os.name == "nt", "Windows can't create a file named CON.json")
    def test_plain_spelling_from_before_the_guard_still_resolves(self):
        day = self.root / "2026-12-02"
        day.mkdir()
        (day / "CON.json").write_text(json.dumps({**form(ticker="CON"), "id": "2026-12-02/CON", "revision": 0}),
                                      encoding="utf-8")
        self.assertEqual(reads.load("2026-12-02/CON", self.root)["id"], "2026-12-02/CON")
        with self.assertRaisesRegex(ValueError, "--replace"):
            reads.save(form(ticker="CON"), DAY, self.root)
        self.assertEqual(reads.save(form(ticker="CON"), DAY, self.root, replace=True)["revision"], 1)
        self.assertEqual([f.name for f in day.iterdir()], ["CON_.json"])  # replaced, not duplicated


if __name__ == "__main__":
    unittest.main()
