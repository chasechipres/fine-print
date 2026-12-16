import shutil
import tempfile
import unittest
from datetime import date
from pathlib import Path

from fineprint import reads, winprob
from tests.test_reads import form

DAY = date(2026, 12, 9)


def trade(sym, time, day=DAY):
    return {"time": time, "symbol": sym, "action": "trade", "source": f"read:{day.isoformat()}/{sym}"}


def exit_(sym, time, pnl):
    return {"time": time, "symbol": sym, "action": "exit", "pnl": pnl}


class Add(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.root, self.log = self.dir / "reads", self.dir / "winprob.jsonl"
        reads.save(form(ticker="XYZ"), DAY, root=self.root)

    def add(self, p=0.4, why="guidance raise, gap under the news", sym="XYZ"):
        return winprob.add(sym, DAY, p, why, log=self.log, root=self.root)

    def test_logs_one_forecast_per_read(self):
        row = self.add()
        self.assertEqual((row["id"], row["p"], row["symbol"]), ("2026-12-09/XYZ", 0.4, "XYZ"))
        self.assertEqual(winprob.load(self.log), [row])

    def test_the_first_forecast_stands(self):
        self.add()
        with self.assertRaisesRegex(ValueError, "first one stands"):
            self.add(p=0.7)
        self.assertEqual(len(winprob.load(self.log)), 1)

    def test_refuses_a_bad_probability_or_no_reason(self):
        for p in (-0.1, 1.2, True):
            with self.assertRaisesRegex(ValueError, "probability"):
                self.add(p=p)
        with self.assertRaisesRegex(ValueError, "reason"):
            self.add(why="  ")
        self.assertEqual(winprob.load(self.log), [])

    def test_needs_a_saved_read(self):
        with self.assertRaisesRegex(ValueError, "no read"):
            self.add(sym="ABC")


class Outcome(unittest.TestCase):
    row = {"id": "2026-12-09/XYZ", "date": "2026-12-09", "symbol": "XYZ", "p": 0.6}

    def test_a_profitable_exit_is_a_win(self):
        j = [trade("XYZ", "2026-12-09T09:36:00"), exit_("XYZ", "2026-12-09T11:02:00", 12.5)]
        self.assertEqual(winprob.outcome(self.row, j), {"status": "closed", "won": 1, "pnl": 12.5})

    def test_a_flat_or_losing_exit_is_a_loss(self):
        for pnl in (0, -8.0):
            j = [trade("XYZ", "2026-12-09T09:36:00"), exit_("XYZ", "2026-12-09T15:50:00", pnl)]
            self.assertEqual(winprob.outcome(self.row, j)["won"], 0)

    def test_an_earlier_exit_of_the_same_symbol_doesnt_count(self):
        j = [exit_("XYZ", "2026-12-08T15:50:00", 30.0), trade("XYZ", "2026-12-09T09:36:00")]
        self.assertEqual(winprob.outcome(self.row, j), {"status": "open"})

    def test_no_trade_once_the_day_is_over(self):
        self.assertEqual(winprob.outcome(self.row, [], today=date(2026, 12, 10)), {"status": "no_trade"})
        self.assertEqual(winprob.outcome(self.row, [], today=DAY), {"status": "pending"})


class Summary(unittest.TestCase):
    def test_brier_and_buckets(self):
        rows, j = [], []
        for i, (p, pnl) in enumerate([(0.3, -5.0), (0.3, 10.0), (0.7, 10.0), (0.7, 8.0)]):
            sym = f"S{i}"
            rows.append({"id": f"2026-12-09/{sym}", "date": "2026-12-09", "symbol": sym, "p": p})
            j += [trade(sym, f"2026-12-09T09:3{i}:00"), exit_(sym, f"2026-12-09T15:5{i}:00", pnl)]
        rows.append({"id": "2026-12-09/NT", "date": "2026-12-09", "symbol": "NT", "p": 0.9})  # never traded
        s = winprob.summary(rows, j, today=date(2026, 12, 10))
        # (0.3-0)^2 + (0.3-1)^2 + (0.7-1)^2 * 2 = 0.09 + 0.49 + 0.18 = 0.76, over 4
        self.assertEqual((s["forecasts"], s["closed"], s["no_trade"], s["brier"]), (5, 4, 1, 0.19))
        by = {b["bucket"]: b for b in s["buckets"]}
        self.assertEqual((by["0.2-0.4"]["n"], by["0.2-0.4"]["win_rate"]), (2, 0.5))
        self.assertEqual((by["0.6-0.8"]["n"], by["0.6-0.8"]["win_rate"]), (2, 1.0))
        self.assertIsNone(by["0.8-1.0"]["mean_p"])  # the untraded 0.9 isn't scored

    def test_a_certain_forecast_lands_in_the_top_bucket(self):
        rows = [{"id": "2026-12-09/A", "date": "2026-12-09", "symbol": "A", "p": 1.0}]
        j = [trade("A", "2026-12-09T09:36:00"), exit_("A", "2026-12-09T10:00:00", 5.0)]
        s = winprob.summary(rows, j)
        self.assertEqual(([b["n"] for b in s["buckets"]], s["brier"]), ([0, 0, 0, 0, 1], 0.0))

    def test_nothing_resolved(self):
        s = winprob.summary([], [])
        self.assertEqual((s["forecasts"], s["brier"], s["baseline"]), (0, None, 0.25))


if __name__ == "__main__":
    unittest.main()
