import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from fineprint import main, scan

GUIDE = ("results holds at most 200 rows, and a total_items of 201 means more than 200 instruments match.")


def universe(n=369):
    """n large caps gapping 2-6%, last prices 5.50 up to well over 500, like 2026-12-17's large-cap scan."""
    out = []
    for i in range(n):
        close = round(5 + i * 1.5, 2)
        gap = 0.02 + (i % 5) / 100
        out.append({"Symbol": f"S{i:03d}", "% Change": f"{gap:.4f}", "Last": f"{close * (1 + gap):.4f}",
                    "price": f"{close:.2f}", "Market cap": f"{(5 + i) * 1e9:.0f}"})
    return out


def answer(cols, total=None, sorted_by="Last desc"):
    """A preview_scan answer as the MCP gives it: the first 200 rows, highest last price first."""
    rows = sorted(cols, key=lambda c: -float(c["Last"]))
    return {"data": {"result": {"total_items": len(cols) if total is None else total, "sorted_by": sorted_by,
                                "results": [{"columns": c} for c in rows[:scan.MAX_ROWS]]}}, "guide": GUIDE}


def run_pages(cols):
    """Page through the scan the way CLAUDE.md says: add `price` below the last page's ceiling until complete."""
    pages, ceiling = [], None
    while True:
        rows = [c for c in cols if ceiling is None or float(c["price"]) < ceiling]
        pages.append(scan.page(answer(rows)))
        nxt = scan.next_page(pages[-1])
        if nxt is None:
            return pages
        assert nxt["add_filter"] == "price below"
        ceiling = nxt["value"]


class Pages(unittest.TestCase):
    def test_dec17_one_page_is_short(self):
        p = scan.page(answer(universe()))
        self.assertEqual((p["total_items"], len(p["rows"])), (369, 200))
        m = scan.merge([p])
        self.assertFalse(m["complete"])
        self.assertEqual(m["next_page"]["add_filter"], "price below")
        self.assertEqual(m["next_page"]["value"], min(r["last"] for r in p["rows"]))

    def test_paging_reads_every_name(self):
        cols = universe()
        pages = run_pages(cols)
        self.assertEqual(len(pages), 2)
        m = scan.merge(pages)
        self.assertTrue(m["complete"])
        self.assertEqual({r["symbol"] for r in m["rows"]}, {c["Symbol"] for c in cols})
        self.assertEqual(m["rows_seen"], 369)

    def test_three_pages(self):
        pages = run_pages(universe(450))
        self.assertEqual(len(pages), 3)
        self.assertTrue(scan.merge(pages)["complete"])

    def test_fits_in_one_page(self):
        m = scan.merge([scan.page(answer(universe(179)))])
        self.assertTrue(m["complete"])
        self.assertIsNone(m["next_page"])

    def test_page_with_wrong_filters_is_caught(self):
        # the second page came back whole but holds too few names (say its price filter was too low)
        cols = universe()
        first = scan.page(answer(cols))
        second = scan.page(answer([c for c in cols if float(c["price"]) < 50]))
        m = scan.merge([first, second])
        self.assertFalse(m["complete"])
        self.assertIn("missing", m["note"])

    def test_ceiling_needs_a_gap_up(self):
        cols = universe()
        cols[-1]["% Change"] = "-0.01"  # a gap down on the page: the scan doesn't filter on a gap up, so the
        # last-price ceiling could miss names that closed above it
        self.assertIsNone(scan.next_page(scan.page(answer(cols)))["add_filter"])

    def test_sorted_by_price(self):
        cols = universe()
        rows = sorted(cols, key=lambda c: -float(c["price"]))[:200]
        p = scan.page({"data": {"result": {"total_items": 369, "sorted_by": {"column": "price", "direction": "desc"},
                                           "results": [{"columns": c} for c in rows]}}})
        nxt = scan.next_page(p)
        self.assertEqual(nxt["add_filter"], "price below")
        self.assertEqual(nxt["value"], round(min(float(c["price"]) for c in rows) + 0.01, 2))

    def test_unknown_sort(self):
        self.assertIsNone(scan.next_page(scan.page(answer(universe(), sorted_by="Volume desc")))["add_filter"])

    def test_refuses_other_shapes(self):
        with self.assertRaises(ValueError):
            scan.page({"data": {"items": []}})


class Screen(unittest.TestCase):
    ROWS = [{"symbol": s, "gap_pct": 3.0, "last": 10.0, "close": 9.7, "cap_b": cap} for s, cap in
            [("NVDA", 2959), ("SPY", None), ("NVDL", None), ("MRNA", 89.3), ("WFC", 250.0), ("NAC", 2.0),
             ("ETHA", None), ("RDW", None), ("SNDK", 105.0)]]

    def test_reasons(self):
        r = scan.screen(self.ROWS, min_cap_b=10, blocked=scan.blocked_symbols({"NVDA": "own stock"}, ["NVDL"]),
                        exclude={"MRNA"}, stale={"WFC"})
        self.assertEqual([k["symbol"] for k in r["keep"]], ["SNDK"])
        self.assertEqual(r["skipped"]["blocked"], ["NVDA", "NVDL"])
        self.assertEqual(r["skipped"]["in_first_scan"], ["MRNA"])
        self.assertEqual(r["skipped"]["stale_gap"], ["WFC"])
        self.assertEqual(r["skipped"]["under_min_cap"], ["NAC"])
        self.assertEqual(r["needs_cap"], ["SPY", "ETHA", "RDW"])   # blank caps aren't dropped unread
        self.assertEqual(sum(r["skipped_counts"].values()), 5)

    def test_a_leveraged_fund_with_a_market_cap_is_dropped(self):
        rows = [{"symbol": s, "gap_pct": 5.0, "last": 10.0, "close": 9.5, "cap_b": cap} for s, cap in
                [("SOXS", 0.886), ("GGLL", 0.973), ("KORU", 0.803), ("YINN", 0.443), ("MLYS", 1.189)]]  # Dec 18 and 21
        r = scan.screen(rows)
        self.assertEqual([k["symbol"] for k in r["keep"]], ["MLYS"])
        self.assertEqual(r["skipped"]["leveraged_fund"], ["SOXS", "GGLL", "KORU", "YINN"])

    def test_caps_fill_blanks(self):
        caps = scan.caps_from([{"symbol": "RDW", "market_cap": "1400000000.0"}, {"symbol": "ETHA", "market_cap": None},
                               {"symbol": "SPY", "market_cap": "600000000000"}])
        r = scan.screen(self.ROWS, min_cap_b=10, caps=caps)
        self.assertEqual((r["needs_cap"], r["skipped"]["leveraged_fund"]), ([], ["NVDL"]))
        self.assertEqual(r["skipped"]["no_market_cap"], ["ETHA"])
        self.assertIn("RDW", r["skipped"]["under_min_cap"])
        self.assertIn("SPY", [k["symbol"] for k in r["keep"]])

    def test_every_row_lands_once(self):
        r = scan.screen(self.ROWS, blocked={"NVDA": "x"}, exclude={"MRNA"})
        placed = [k["symbol"] for k in r["keep"]] + r["needs_cap"] + [s for v in r["skipped"].values() for s in v]
        self.assertEqual(sorted(placed), sorted(x["symbol"] for x in self.ROWS))


class Command(unittest.TestCase):
    def fp(self, *argv):
        buf = io.StringIO()
        with mock.patch("fineprint.guardrails.load", return_value={"blocked": [{"name": "own", "symbols": ["S368"]}]}), \
                mock.patch("sys.argv", ["fp", *argv]), redirect_stdout(buf):
            main()
        return json.loads(buf.getvalue())

    def test_pages_from_files(self):
        cols = universe()
        with tempfile.TemporaryDirectory() as d:
            files = []
            for i, p in enumerate(run_pages(cols)):
                f = Path(d) / f"p{i}.json"
                rows = [{"columns": {"Symbol": r["symbol"], "% Change": r["gap_pct"] / 100, "Last": r["last"],
                                     "price": r["close"], "Market cap": r["cap_b"] * 1e9}} for r in p["rows"]]
                f.write_text(json.dumps({"data": {"result": {"total_items": p["total_items"],
                                                             "sorted_by": p["sorted_by"], "results": rows}}}))
                files += ["--file", str(f)]
            short = self.fp("scan", *files[:2], "--min-cap-b", "10")
            self.assertFalse(short["complete"])
            self.assertIn("warning", short)
            full = self.fp("scan", *files, "--min-cap-b", "10", "--stale", "S367")
        self.assertTrue(full["complete"])
        self.assertEqual(full["skipped"]["blocked"], ["S368"])
        self.assertEqual(full["skipped"]["stale_gap"], ["S367"])
        self.assertEqual(full["skipped_counts"]["under_min_cap"], 5)   # S000-S004: $5-9B
        self.assertEqual(len(full["keep"]), 369 - 7)


def evening(n=9, total=None, with_column=True):
    """The evening scan: names up 4-8% after hours. "% Change" is the whole day's move from yesterday's close (on a
    rally, big and unrelated); "AH chg" is the move since today's close, the one the evening cycle screens on."""
    out = []
    for i in range(n):
        close = round(6 + i * 2.5, 2)
        ah = 0.04 + (i % 5) / 100
        cols = {"Symbol": f"E{i:03d}", "% Change": f"{-0.03 + (i % 7) / 100:.4f}", "Last": f"{close * (1 + ah):.4f}",
                "price": f"{close:.2f}", "Market cap": f"{(1 + i) * 1e9:.0f}"}
        if with_column:
            cols["AH chg"] = f"{ah:.4f}"
        out.append(cols)
    return out


class AfterHours(unittest.TestCase):
    def test_gap_is_the_after_hours_move(self):
        cols = evening()
        p = scan.page(answer(cols), after_hours=True)
        got = {r["symbol"]: r["gap_pct"] for r in p["rows"]}
        self.assertEqual(got, {c["Symbol"]: round(float(c["AH chg"]) * 100, 2) for c in cols})
        # the pre-market reading of the same rows takes the whole day's move instead
        day = {r["symbol"]: r["gap_pct"] for r in scan.page(answer(cols))["rows"]}
        self.assertNotEqual(got, day)

    def test_expression_key_works_too(self):
        cols = [{**{k: v for k, v in c.items() if k != "AH chg"}, "tradeAllDay.price / price - 1": c["AH chg"]}
                for c in evening()]
        self.assertTrue(all(r["gap_pct"] >= 4 for r in scan.page(answer(cols), after_hours=True)["rows"]))

    def test_pages_on_the_after_hours_move(self):
        # 260 after-hours movers, some down on the day: the pre-market reading can't page them (a row "gaps down"),
        # the after-hours one can, and every name is read once
        cols = evening(260)
        self.assertTrue(any(float(c["% Change"]) < 0 for c in cols))
        self.assertIsNone(scan.next_page(scan.page(answer(cols)))["add_filter"])
        pages, ceiling = [], None
        while True:
            rows = [c for c in cols if ceiling is None or float(c["price"]) < ceiling]
            pages.append(scan.page(answer(rows), after_hours=True))
            nxt = scan.next_page(pages[-1])
            if nxt is None:
                break
            self.assertEqual(nxt["add_filter"], "price below")
            ceiling = nxt["value"]
        self.assertEqual(len(pages), 2)
        m = scan.merge(pages)
        self.assertTrue(m["complete"])
        self.assertEqual({r["symbol"] for r in m["rows"]}, {c["Symbol"] for c in cols})

    def test_missing_column_is_flagged(self):
        out = scan.run([scan.page(answer(evening(with_column=False)), after_hours=True)])
        self.assertEqual(out["gap"], "after_hours")
        self.assertEqual(len(out["no_after_hours_change"]), 9)
        self.assertIn("AH chg", out["warning"])

    def test_premarket_output_unchanged(self):
        out = scan.run([scan.page(answer(universe(179)))])
        self.assertNotIn("gap", out)
        self.assertNotIn("warning", out)

    def test_command_flag(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "eve.json"
            f.write_text(json.dumps(answer(evening())))
            buf = io.StringIO()
            with mock.patch("fineprint.guardrails.load", return_value={"blocked": []}), \
                    mock.patch("sys.argv", ["fp", "scan", "--file", str(f), "--after-hours"]), redirect_stdout(buf):
                main()
        out = json.loads(buf.getvalue())
        self.assertTrue(out["complete"])
        self.assertEqual(out["gap"], "after_hours")
        self.assertTrue(all(r["gap_pct"] >= 4 for r in out["keep"]))
