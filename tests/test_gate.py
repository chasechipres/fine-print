import unittest

from fineprint import exits, gate
from tests.test_reads import form


def failed(read):
    return {c["check"] for c in gate.evaluate(read) if not c["ok"]}


class InplayLong(unittest.TestCase):
    def test_a_good_read_passes(self):
        self.assertEqual(failed(form()), set())
        self.assertTrue(gate.passes(form()))

    def test_each_rule(self):
        self.assertEqual(failed(form(catalyst_type="analyst")), {"catalyst"})
        self.assertEqual(failed(form(is_new=False)), {"new"})
        self.assertEqual(failed(form(materiality=3)), {"materiality"})
        self.assertEqual(failed(form(gap_fits_news="over")), {"gap_fits_news"})
        self.assertEqual(failed(form(red_flags=["dilution"])), {"red_flags"})
        self.assertEqual(failed(form(confidence=0.4)), {"confidence"})
        self.assertEqual(failed(form(gap_pct=-3.0)), {"gap_up"})
        self.assertEqual(failed(form(gap_pct=None)), {"gap_up"})  # a read without the gap can't pass a long
        self.assertEqual(failed(form(gap_pct=gate.MIN_GAP_PCT - 0.5)), {"gap_up"})  # up, but not in play
        self.assertEqual(failed(form(gap_pct=gate.MIN_GAP_PCT)), set())

    def test_large_cap_path(self):
        small = gate.LARGE_CAP_MIN_GAP_PCT
        big = gate.LARGE_CAP_MIN_USD_B
        # a $10B+ company is in play from a 2% gap; every other check still applies
        self.assertEqual(failed(form(gap_pct=small, market_cap_b=big)), set())
        self.assertEqual(failed(form(gap_pct=small, market_cap_b=250)), set())
        self.assertEqual(failed(form(gap_pct=small - 0.1, market_cap_b=250)), {"gap_up"})
        self.assertEqual(failed(form(gap_pct=small, market_cap_b=250, materiality=3)), {"materiality"})
        # under $10B, or with no cap in the read, the 4% floor stands
        self.assertEqual(failed(form(gap_pct=3.0, market_cap_b=big - 0.5)), {"gap_up"})
        self.assertEqual(failed(form(gap_pct=3.0)), {"gap_up"})
        detail = {c["check"]: c["detail"] for c in gate.evaluate(form(gap_pct=2.5, market_cap_b=40))}["gap_up"]
        self.assertIn("large cap ($40B)", detail)

    def test_challenge(self):
        weakened = {"verdict": "weakened", "notes": "the contract is a renewal"}
        broken = {"verdict": "broken", "notes": "the news is a year old"}
        # weakened keeps the score: a 4 stays a 4 (it took a point off until 2026-12-19)
        self.assertEqual(gate.materiality(form(challenge=weakened)), 4)
        self.assertEqual(failed(form(challenge=weakened)), set())
        self.assertEqual(failed(form(materiality=3, challenge=weakened)), {"materiality"})  # never raises a 3
        # broken blocks the trade at any score
        self.assertEqual(failed(form(challenge=broken)), {"challenge"})
        self.assertEqual(failed(form(materiality=5, challenge=broken)), {"challenge"})
        detail = {c["check"]: c["detail"] for c in gate.evaluate(form(challenge=weakened))}
        self.assertEqual(detail["challenge"], "weakened")

    def test_contracts_need_a_dollar_figure_and_earnings_a_real_beat(self):
        self.assertEqual(failed(form(catalyst_type="contract", dollar_size_stated=False)), {"dollar_size"})
        self.assertEqual(failed(form(catalyst_type="contract", dollar_size_stated=True)), set())
        self.assertEqual(failed(form(catalyst_type="earnings", quality="one_time")), {"beat_quality"})

    def test_earnings_path(self):
        beat = dict(catalyst_type="earnings", quality="operational", guidance_change_pct=None, gap_fits_news="fits")
        big = gate.EARNINGS_MIN_GAP_PCT
        # an earnings read at 3 passes with a gap of 8% or more ...
        self.assertEqual(failed(form(**beat, materiality=3, gap_pct=big)), set())
        self.assertEqual(failed(form(**beat, materiality=3, gap_pct=14.2)), set())
        # ... and a weakened 3 still does: weakened doesn't lower the score
        weakened = {"verdict": "weakened", "notes": "the beat matched the whisper number"}
        self.assertEqual(failed(form(**beat, materiality=3, challenge=weakened, gap_pct=16.5)), set())
        # below 8% it still needs 4
        self.assertEqual(failed(form(**beat, materiality=3, gap_pct=big - 0.1)), {"materiality"})
        # 2 never passes, and the path doesn't lift the other checks
        self.assertEqual(failed(form(**beat, materiality=2, gap_pct=12.0)), {"materiality"})
        self.assertEqual(failed(form(**{**beat, "gap_fits_news": "over"}, materiality=3, gap_pct=12.0)),
                         {"gap_fits_news"})
        self.assertEqual(failed(form(**{**beat, "quality": "one_time"}, materiality=3, gap_pct=12.0)),
                         {"beat_quality"})
        self.assertEqual(failed(form(**beat, materiality=3, gap_pct=12.0, red_flags=["dilution"])), {"red_flags"})
        self.assertEqual(failed(form(**beat, materiality=3, gap_pct=12.0, is_new=False)), {"new"})
        self.assertEqual(failed(form(**beat, materiality=3, gap_pct=12.0, confidence=0.4)), {"confidence"})
        # only earnings: another catalyst at 3 with a big gap still fails
        self.assertEqual(failed(form(materiality=3, gap_pct=12.0)), {"materiality"})
        self.assertEqual(failed(form(catalyst_type="fda", materiality=3, gap_pct=15.9)), {"materiality"})
        detail = next(c["detail"] for c in gate.evaluate(form(**beat, materiality=3, gap_pct=12.0))
                      if c["check"] == "materiality")
        self.assertIn("earnings path", detail)

    def test_unknown_strategy(self):
        with self.assertRaises(ValueError):
            gate.evaluate(form(), "wheel")


class Orb(unittest.TestCase):
    def test_order_from_the_range(self):
        o = gate.orb(50.00, 49.00)
        self.assertEqual((o["entry_stop"], o["entry_limit"], o["stop"], o["target"]), (50.01, 50.11, 49.0, 52.03))
        self.assertGreaterEqual(o["reward_risk_at_limit"], exits.MIN_REWARD_RISK)
        # the plan is added from the trigger, so it clears the reward:risk floor there too
        self.assertGreaterEqual(exits.reward_risk("bullish", o["entry_stop"], o["stop"], o["target"]),
                                exits.MIN_REWARD_RISK)

    def test_narrow_range_caps_the_limit_at_the_reward_risk_floor(self):
        o = gate.orb(10.02, 10.00)  # the cent of slack alone would leave 1.25 at the limit
        self.assertEqual((o["entry_stop"], o["entry_limit"], o["target"]), (10.03, 10.03, 10.09))
        self.assertGreaterEqual(o["reward_risk_at_limit"], exits.MIN_REWARD_RISK)
        for high, low in ((10.05, 10.0), (50.0, 49.9), (123.45, 121.0)):
            self.assertGreaterEqual(gate.orb(high, low)["reward_risk_at_limit"], exits.MIN_REWARD_RISK)

    def test_sized_from_the_limit(self):
        o = gate.orb(50.00, 49.00, account=5000, pct=2)
        self.assertEqual(o["size"]["shares"], 90)  # $100 risk / (50.11 - 49.00)

    def test_bad_range(self):
        with self.assertRaises(ValueError):
            gate.orb(49, 50)


if __name__ == "__main__":
    unittest.main()
