import unittest
from datetime import date

from fineprint import preflight
from fineprint.preflight import Candidate, Context
from tests.test_reads import form

TODAY = date(2026, 12, 2)  # Wednesday
RID = "2026-12-02/ORCL"


def load(rid, **over):
    if rid != RID:
        raise ValueError(f"no read {rid}")
    return {**form(**over), "id": rid, "revision": 0}


def ctx(**kw):
    base = dict(today=TODAY, blocks={"SPY": "401k"}, plans=[], journal=[], opened_today=0, max_new_per_day=3,
                load_read=load, earnings=lambda s: None, sector=lambda s: "Technology")
    return Context(**{**base, **kw})


def good(**kw):
    base = dict(symbol="ORCL", price=145, stop=141, target=153, source=f"read:{RID}")
    return Candidate(**{**base, **kw})


def failed(checks):
    return {c["check"] for c in checks if not c["ok"]}


def plan(sym, stop=100, price=110):
    return {"symbol": sym, "direction": "bullish", "stop": stop, "price": price}


class Preflight(unittest.TestCase):
    def test_clean_trade_passes(self):
        self.assertEqual(failed(preflight.evaluate(good(), ctx())), set())

    def test_blocked_and_reward_risk(self):
        self.assertIn("blocked", failed(preflight.evaluate(good(symbol="SPY"), ctx())))
        self.assertIn("reward_risk", failed(preflight.evaluate(good(target=150), ctx())))

    def test_needs_todays_saved_read(self):
        self.assertIn("read", failed(preflight.evaluate(good(source="https://x.com/a/status/1"), ctx())))
        self.assertIn("read", failed(preflight.evaluate(good(source="read:2026-12-01/ORCL"), ctx())))
        self.assertIn("read", failed(preflight.evaluate(good(), ctx(today=date(2026, 12, 3)))))

    def test_read_must_pass_the_gate(self):
        weak = ctx(load_read=lambda rid: load(rid, materiality=3))
        checks = {c["check"]: c for c in preflight.evaluate(good(), weak)}
        self.assertFalse(checks["gate"]["ok"])
        self.assertIn("materiality", checks["gate"]["detail"])

    def test_unknown_strategy_is_a_fail_not_a_crash(self):
        checks = {c["check"]: c for c in preflight.evaluate(good(strategy="inplay"), ctx())}
        self.assertFalse(checks["gate"]["ok"])
        self.assertIn("unknown strategy", checks["gate"]["detail"])

    def test_earnings_soon(self):
        self.assertIn("earnings", failed(preflight.evaluate(good(), ctx(earnings=lambda s: date(2026, 12, 4)))))
        self.assertNotIn("earnings", failed(preflight.evaluate(good(), ctx(earnings=lambda s: date(2026, 12, 2)))))

    def test_open_risk_counts_only_positions_below_breakeven(self):
        risky = [plan(s) for s in "ABCDE"]
        self.assertIn("open_risk", failed(preflight.evaluate(good(), ctx(plans=risky, sector=None))))
        safe = [plan(s, stop=110) for s in "ABCDE"]
        self.assertNotIn("open_risk", failed(preflight.evaluate(good(), ctx(plans=safe, sector=None))))

    def test_sector_cap(self):
        two = [plan("MSFT"), plan("NVDA")]
        self.assertIn("sector", failed(preflight.evaluate(good(), ctx(plans=two))))

    def test_revenge_window(self):
        loss = [{"symbol": "ORCL", "action": "exit", "pnl": -10, "time": "2026-12-01T15:00:00"}]
        self.assertIn("revenge", failed(preflight.evaluate(good(), ctx(journal=loss))))
        self.assertNotIn("revenge", failed(preflight.evaluate(good(new_setup=True), ctx(journal=loss))))

    def test_daily_count(self):
        self.assertIn("daily_count", failed(preflight.evaluate(good(), ctx(opened_today=3))))


if __name__ == "__main__":
    unittest.main()
