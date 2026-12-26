import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date
from pathlib import Path
from unittest import mock

from fineprint import main, scanrank

DAY = date(2026, 12, 16)
# The 20 gappers' get_equity_fundamentals (bounds extended) at 9:00 ET on 2026-12-16, as the API gave them (strings).
# Gaps from that morning's reads and scan; ALKS, UMC and CBRS weren't recorded, so theirs are placeholders over 4%.
DEC16 = [
    ("SNDK", 4.2, "7105836.000000", "116311471.785000", "114537191.118788"),
    ("INTC", 4.7, "3579413.000000", "107698340.881000", "89393028.497173"),
    ("ABSI", 4.4, "892095.000000", "8708543.292380", "12613168.795040"),
    ("CRWV", 5.5, "2124118.000000", "58277539.991900", "49692951.831472"),
    ("WULF", 4.8, "1038988.000000", "48047251.518400", "49089015.896502"),
    ("MU", 4.9, "2165192.000000", "38891048.854900", "38595751.109935"),
    ("AMD", 6.8, "1600543.000000", "34847316.545800", "24970122.659566"),
    ("MRVL", 5.3, "975329.000000", "28399286.088300", "25623998.394032"),
    ("SKHY", 5.4, "1742312.000000", "20710165.616900", "16973694.949663"),
    ("APLD", 5.4, "782810.000000", "29179656.271600", "27596648.447444"),
    ("QBTS", 4.0, "727587.000000", "21733739.472900", "25472660.878797"),
    ("AAOI", 5.4, "678827.000000", "11488155.360100", "8695435.100525"),
    ("KLAC", 6.4, "197658.000000", "12410267.283500", "10429012.443194"),
    ("UMC", 4.5, "274124.000000", "13685531.003800", "10643111.286892"),
    ("CBRS", 4.5, "562288.000000", "11656623.283700", "8647651.271916"),
    ("JBL", 19.0, "458754.000000", "1168992.126860", "1233480.805346"),
    ("XENE", 25.9, "863236.000000", "1334512.521070", "1184415.103968"),
    ("ALKS", 4.5, "236766.000000", "1751841.875090", "1984312.341161"),
    ("EXK", 16.0, "2113102.000000", "8463080.551330", "6137768.078023"),
    ("STM", 8.7, "715951.000000", "10013794.672500", "8093639.881956"),
]


def rows(day="2026-12-16"):
    return [{"symbol": s, "gap_pct": g, "volume": v, "market_date": day, "average_volume_30_days": a30,
             "average_volume": a} for s, g, v, a30, a in DEC16]


class Rank(unittest.TestCase):
    def test_dec16_reads_this_mornings_volume(self):
        r = scanrank.rank(rows(), DAY)
        read = [s["symbol"] for s in r["read"]]
        self.assertEqual(read[:3], ["XENE", "JBL", "EXK"])
        jbl = next(s for s in r["read"] if s["symbol"] == "JBL")
        self.assertEqual((jbl["rank"], jbl["rel_volume_pct"]), (2, 39.2))
        self.assertEqual(len(read), 15)
        self.assertIn("KLAC", [s["symbol"] for s in r["ranked_out"]])
        self.assertEqual((r["date"], r["no_volume_today"], len(r["ranked_out"])), ("2026-12-16", 0, 5))

    def test_a_stale_market_date_ranks_last(self):
        rs = rows()
        rs[0] = dict(rs[0], market_date="2026-12-15")  # SNDK: yesterday's volume
        r = scanrank.rank(rs, DAY, top=20)
        last = r["read"][-1]
        self.assertEqual((last["symbol"], last["rel_volume_pct"], r["no_volume_today"]), ("SNDK", None, 1))
        self.assertIn("2026-12-15", last["note"])

    def test_ties_go_to_more_volume_then_the_bigger_gap(self):
        r = scanrank.rank([{"symbol": "A", "gap_pct": 5, "volume": "100", "market_date": "2026-12-16",
                            "average_volume_30_days": "1000"},
                           {"symbol": "B", "gap_pct": 9, "volume": "100", "market_date": "2026-12-16",
                            "average_volume_30_days": "1000"},
                           {"symbol": "C", "gap_pct": 4, "volume": "200", "market_date": "2026-12-16",
                            "average_volume_30_days": "2000"}], DAY)
        self.assertEqual([s["symbol"] for s in r["read"]], ["C", "B", "A"])

    def test_one_read_per_company(self):
        r = scanrank.rank([{"symbol": s, "volume": v, "market_date": "2026-12-16", "average_volume_30_days": "1000"}
                           for s, v in (("GOOGL", "300"), ("GOOG", "400"), ("AMD", "350"))], DAY, top=2)
        self.assertEqual([(s["symbol"], s["rank"]) for s in r["read"]], [("GOOG", 1), ("AMD", 2)])
        self.assertEqual([(s["symbol"], s["same_company_as"]) for s in r["same_company"]], [("GOOGL", "GOOG")])
        self.assertEqual(r["ranked_out"], [])

    def test_missing_average_falls_back_then_has_no_rel(self):
        r = scanrank.rank([{"symbol": "A", "volume": "500", "market_date": "2026-12-16",
                            "average_volume_30_days": None, "average_volume": "1000"},
                           {"symbol": "B", "volume": "500", "market_date": "2026-12-16", "average_volume": ""},
                           {"symbol": "a", "volume": "900", "market_date": "2026-12-16", "average_volume": "1000"}],
                          DAY)
        self.assertEqual([(s["symbol"], s["rel_volume_pct"]) for s in r["read"]], [("A", 50.0), ("B", None)])
        self.assertEqual(r["read"][1]["note"], "no average volume")


class Cli(unittest.TestCase):
    def run_cli(self, *argv, stdin=None):
        buf = io.StringIO()
        with mock.patch("sys.argv", ["fp", "rank", *argv]), redirect_stdout(buf), \
                mock.patch("sys.stdin", io.StringIO(stdin or "")):
            main()
        return json.loads(buf.getvalue())

    def test_a_file_of_rows_and_a_raw_answer(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "rows.json"
            f.write_text(json.dumps(rows()), encoding="utf-8")
            out = self.run_cli("--file", str(f), "--date", "2026-12-16", "--top", "3")
            self.assertEqual([s["symbol"] for s in out["read"]], ["XENE", "JBL", "EXK"])
            raw = {"data": {"results": [{k: v for k, v in r.items() if k != "gap_pct"} for r in rows()]}}
            f.write_text(json.dumps([raw, raw]), encoding="utf-8")  # two calls' answers, deduped
            out = self.run_cli("--file", str(f), "--date", "2026-12-16")
            self.assertEqual((out["read"][1]["symbol"], len(out["read"]) + len(out["ranked_out"])), ("JBL", 20))
        out = self.run_cli("--date", "2026-12-16", stdin=json.dumps(raw))
        self.assertEqual(out["read"][0]["symbol"], "XENE")


if __name__ == "__main__":
    unittest.main()
