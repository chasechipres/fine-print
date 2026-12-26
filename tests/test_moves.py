"""Tests for the read's expected move (moves.py)."""

import math
import random
import unittest

from fineprint import moves, options

from tests.test_options import NOW, TODAY, chain
from tests.test_reads import form


def read(atr=4.8, **kw):
    return {**form(**{"gap_fits_news": "fits", **kw}), "trend": {"atr_pct": atr}}


class Expected(unittest.TestCase):
    def test_a_normal_day_times_what_the_news_is_worth(self):
        self.assertEqual(moves.expected(read()), {"pct": 3.0, "normal_pct": 3.0, "multiple": 1.0})
        for kw, pct in (({"gap_fits_news": "under"}, 4.5), ({"materiality": 5}, 4.5), ({"materiality": 3}, 3.0),
                        ({"gap_fits_news": "under", "materiality": 5}, 6.0), ({"gap_fits_news": "over"}, 1.5),
                        ({"materiality": 2}, 1.5), ({"gap_fits_news": "over", "materiality": 1}, 0.0)):
            self.assertEqual(moves.expected(read(**kw))["pct"], pct, kw)

    def test_a_weakened_challenge_doesnt_lower_it(self):
        self.assertEqual(moves.expected(read(challenge={"verdict": "weakened", "notes": "x"}))["pct"], 3.0)

    def test_nothing_to_go_on(self):
        self.assertEqual(moves.expected(read(catalyst_type="none_found")), {"pct": None, "missing": "no news found"})
        new_listing = {**form(), "trend": {"missing": "3 daily bars"}}
        self.assertEqual(moves.expected(new_listing)["missing"], "no ATR: 3 daily bars")
        self.assertEqual(moves.expected(form()), {"pct": None, "missing": "no ATR: not measured"})

    def test_mlys_on_dec_21(self):
        self.assertEqual(moves.expected(read(6.58, catalyst_type="fda", materiality=4))["pct"], 4.11)

    def test_range_to_move_is_a_random_walks(self):
        self.assertAlmostEqual(moves.RANGE_TO_MOVE, math.sqrt(8 / math.pi), places=1)
        rng, ranges, ends = random.Random(1), [], []
        for _ in range(400):
            x = hi = lo = 0.0
            for _ in range(400):
                x += rng.gauss(0, 1 / 20)
                hi, lo = max(hi, x), min(lo, x)
            ranges.append(hi - lo)
            ends.append(x * x)
        ratio = sum(ranges) / 400 / math.sqrt(sum(ends) / 400)
        self.assertAlmostEqual(ratio, moves.RANGE_TO_MOVE, delta=0.15)


class NotTooGenerous(unittest.TestCase):
    def test_options_priced_at_the_normal_day_dont_pass_as_a_cheap_call(self):
        """An ordinary day on fairly priced options must not look like a bargain: the call needs more than that."""
        def pick(move):
            return options.pick(form(expected_move_pct=move), chain(), 100.2, 97.0, 10_000, 8, 3, today=TODAY, now=NOW)

        implied = pick(0.1)["implied_move_pct"]
        atr = implied * moves.RANGE_TO_MOVE
        same = moves.expected(read(atr))["pct"]
        self.assertAlmostEqual(same, implied, delta=0.01)
        r = pick(min(same, implied))
        self.assertNotEqual(r["choice"], "call")
        r = pick(atr)
        self.assertEqual(r["choice"], "call")  # what the raw ATR would have done


if __name__ == "__main__":
    unittest.main()
