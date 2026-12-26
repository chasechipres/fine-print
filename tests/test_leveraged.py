import unittest

from fineprint import guardrails, hook, leveraged

from tests.test_guardrails import CFG, TODAY


class Funds(unittest.TestCase):
    def test_lookup(self):
        self.assertEqual(leveraged.underlying("nvdl"), ("NVDA", 2))
        self.assertEqual(leveraged.underlying("NVD"), ("NVDA", -2))
        self.assertIsNone(leveraged.underlying("NVDA"))

    def test_is_fund(self):
        self.assertTrue(all(map(leveraged.is_fund, ("SOXS", "koru", "YINN", "GGLL"))))
        self.assertFalse(leveraged.is_fund("GOOGL"))
        self.assertEqual(leveraged.INDEX_FUNDS & set(leveraged.FUNDS), set())


class HookBlocksTheFund(unittest.TestCase):
    def test_fund_on_a_blocked_stock_is_refused(self):
        cfg = {**CFG, "blocked": [{"name": "held", "symbols": ["NVDA"], "until": ""}]}
        order = hook.normalize("mcp__robinhood-trading__place_equity_order",
                               {"account_number": "X", "symbol": "NVDL", "side": "buy", "type": "limit",
                                "quantity": "1", "limit_price": "33"})
        ok, why = guardrails.check(cfg, order, [], TODAY)
        self.assertFalse(ok)
        self.assertIn("NVDA", why)


if __name__ == "__main__":
    unittest.main()
