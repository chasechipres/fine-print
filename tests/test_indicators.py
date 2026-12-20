import unittest

from fineprint.indicators import atr, dmi, ema, rsi


class Indicators(unittest.TestCase):
    def test_ema(self):
        self.assertEqual(ema([10.0] * 5, 3), [10.0] * 5)
        out = ema([10.0, 20.0, 20.0], 3)  # k = 0.5
        self.assertEqual(out, [10.0, 15.0, 17.5])

    def test_rsi(self):
        self.assertEqual(rsi(list(range(1, 17))), 100.0)                     # only gains
        self.assertAlmostEqual(rsi(list(range(16, 0, -1))), 0.0)             # only losses
        self.assertAlmostEqual(rsi([10, 11] * 8 + [10]), 50.0)               # equal gains and losses

    def test_atr_uses_the_true_range(self):
        highs, lows, closes = [11.0] * 15, [9.0] * 15, [10.0] * 15
        self.assertEqual(atr(highs, lows, closes), 2.0)
        closes[-2] = 14.0  # a gap: the last bar's true range is |low - prior close| = 5
        self.assertAlmostEqual(atr(highs, lows, closes), (2.0 * 13 + 5.0) / 14)


class DirectionalMovement(unittest.TestCase):
    def test_a_steady_climb_is_all_trend(self):
        # each bar one higher: +DM 1, -DM 0, true range 1.5 (the high against the prior close)
        highs = [i + 1.0 for i in range(5)]
        lows = [float(i) for i in range(5)]
        closes = [i + 0.5 for i in range(5)]
        d = dmi(highs, lows, closes, period=2)
        self.assertAlmostEqual(d["adx"], 100.0)
        self.assertAlmostEqual(d["plus_di"], 100 / 1.5)
        self.assertEqual(d["minus_di"], 0.0)

    def test_a_fall_points_the_other_way(self):
        highs = [100.0 - i for i in range(40)]
        d = dmi(highs, [h - 1 for h in highs], [h - 0.5 for h in highs])
        self.assertGreater(d["adx"], 25)
        self.assertGreater(d["minus_di"], d["plus_di"])

    def test_a_flat_or_choppy_stock_has_a_low_adx(self):
        flat = dmi([11.0] * 30, [9.0] * 30, [10.0] * 30)
        self.assertEqual(flat["adx"], 0.0)
        highs = [11.0, 12.0] * 20  # up a point, down a point, over and over
        chop = dmi(highs, [h - 2 for h in highs], [h - 1 for h in highs])
        self.assertLess(chop["adx"], 25)

    def test_needs_two_periods_of_bars(self):
        with self.assertRaisesRegex(ValueError, "29 bars"):
            dmi([1.0] * 28, [1.0] * 28, [1.0] * 28)


if __name__ == "__main__":
    unittest.main()
