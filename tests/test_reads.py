import json
import os
import tempfile
import unittest
from datetime import date
from pathlib import Path

from fineprint import gate, reads


def form(**over) -> dict:
    """A read that passes inplay-long."""
    base = {"ticker": "ORCL", "catalyst_type": "guidance", "is_new": True, "materiality": 4,
            "dollar_size_stated": None, "guidance_change_pct": 8.0, "quality": None, "gap_fits_news": "under",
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
        del f["challenge"]
        self.assertEqual(reads.validate(f), ["missing field challenge"])
        errs = reads.validate(form(materiality=6, gap_fits_news="huge", red_flags=["vibes"], confidence=True))
        self.assertEqual([e.split(":")[0] for e in errs], ["materiality", "gap_fits_news", "red_flags", "confidence"])

    def test_expected_move(self):
        for ok in (None, 0, 3.5, 12):
            self.assertEqual(reads.validate(form(expected_move_pct=ok)), [], ok)
        for bad in (-1, "5%", True):
            self.assertEqual(reads.validate(form(expected_move_pct=bad))[0].split(":")[0], "expected_move_pct", bad)

    def test_market_cap(self):
        self.assertEqual(reads.validate(form(market_cap_b=42.5)), [])
        self.assertEqual(reads.validate(form(market_cap_b=None)), [])
        for bad in (0, -3, "10B"):
            self.assertEqual(reads.validate(form(market_cap_b=bad))[0].split(":")[0], "market_cap_b", bad)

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

    def test_challenge_needs_a_verdict_and_notes(self):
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

    def test_invalid_form_is_refused(self):
        with self.assertRaisesRegex(ValueError, "read refused"):
            reads.save(form(materiality=0), DAY, self.root)

    def test_bad_ids(self):
        for rid in ("ORCL", "2026-12-02/orcl", "2026-13-02/ORCL", "2026-12-02/../X"):
            with self.assertRaises(ValueError):
                reads.path_for(rid, self.root)
        with self.assertRaisesRegex(ValueError, "no read"):
            reads.load("2026-12-02/NVDA", self.root)

    def test_cited(self):
        self.assertEqual(reads.cited(" read:2026-12-02/ORCL"), "2026-12-02/ORCL")
        self.assertIsNone(reads.cited("https://x.com/a/status/1"))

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


class Calibration(unittest.TestCase):
    def test_groups_reads_and_their_pnl(self):
        rs = [{**form(), "id": "2026-12-02/ORCL"}, {**form(ticker="MU", materiality=3), "id": "2026-12-02/MU"}]
        journal = [
            {"time": "2026-12-02T09:40:00", "symbol": "ORCL", "action": "trade", "source": "read:2026-12-02/ORCL"},
            {"time": "2026-12-02T09:20:00", "symbol": "MU", "action": "skip", "source": "read:2026-12-02/MU"},
            {"time": "2026-12-02T15:45:00", "symbol": "ORCL", "action": "exit", "pnl": 42.5},
        ]
        c = reads.calibration(rs, journal, verdict=gate.passes)
        self.assertEqual((c["reads"], c["passed"], c["traded"]), (2, 1, 1))
        self.assertEqual(c["by_materiality"]["4"], {"reads": 1, "passed": 1, "traded": 1, "wins": 1, "pnl": 42.5})
        self.assertEqual(c["by_materiality"]["3"]["traded"], 0)

    def test_groups_by_challenge_verdict(self):
        weakened = {"verdict": "weakened", "notes": "the raise matched the consensus"}
        rs = [{**form(), "id": "2026-12-02/ORCL"},
              {**form(ticker="MU", challenge=weakened), "id": "2026-12-02/MU"},
              {**form(ticker="NET", challenge=weakened), "id": "2026-12-03/NET"}]
        journal = [
            {"time": "2026-12-02T09:40:00", "symbol": "MU", "action": "trade", "source": "read:2026-12-02/MU"},
            {"time": "2026-12-02T15:45:00", "symbol": "MU", "action": "exit", "pnl": -12.0},
        ]
        c = reads.calibration(rs, journal, verdict=gate.passes)
        self.assertEqual(c["passed"], 3)  # a weakened 4 passes the gate
        self.assertEqual(c["by_challenge"]["holds"], {"reads": 1, "passed": 1, "traded": 0, "wins": 0, "pnl": 0.0})
        self.assertEqual(c["by_challenge"]["weakened"], {"reads": 2, "passed": 2, "traded": 1, "wins": 0,
                                                         "pnl": -12.0})


if __name__ == "__main__":
    unittest.main()
