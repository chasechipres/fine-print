import json
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path

from fineprint import options
from tests.test_reads import form

TODAY = date(2026, 12, 16)
NOW = datetime(2026, 12, 16, 14, 45, tzinfo=timezone.utc)  # 9:45 ET
FRESH = "2026-12-16T14:44:30Z"  # 30 seconds before NOW
LIQUID = {"open_interest": 500, "updated_at": FRESH}


def chain(**over):
    """A $100 stock: 100 call IV 0.80 (implied day move 5.04%), the 105 and 110 calls above it."""
    calls = [{"strike": 95, "bid": 7.40, "ask": 7.60, "iv": 0.82, "delta": 0.70, "theta": -0.20, **LIQUID},
             {"strike": 100, "bid": 4.40, "ask": 4.60, "iv": 0.80, "delta": 0.52, "theta": -0.22, **LIQUID},
             {"strike": 105, "bid": 2.45, "ask": 2.55, "iv": 0.78, "delta": 0.35, "theta": -0.18, **LIQUID},
             {"strike": 110, "bid": 1.20, "ask": 1.30, "iv": 0.77, "delta": 0.22, "theta": -0.12, **LIQUID}]
    return {"expiration": "2026-12-24", "calls": calls, "put": {"strike": 100, "bid": 4.30, "ask": 4.50}, **over}


def pick(move, spot=100.2, stop=97.0, account=10000, **kw):
    return options.pick(form(expected_move_pct=move), kw.pop("ch", chain()), spot, stop, account, 8, 3,
                        today=TODAY, now=kw.pop("now", NOW), **kw)


def with_leg(strike, **over):
    """The chain with one strike's call changed."""
    return chain(calls=[dict(c, **over) if c["strike"] == strike else c for c in chain()["calls"]])


class Pick(unittest.TestCase):
    def test_implied_and_straddle_moves(self):
        r = pick(8)
        self.assertEqual((r["atm_strike"], r["implied_move_pct"]), (100, 5.04))
        self.assertEqual(r["straddle_move_pct"], round((4.5 + 4.4) / 100.2 * 100, 2))

    def test_a_move_bigger_than_implied_buys_the_call(self):
        r = pick(8)
        self.assertEqual((r["choice"], r["key"], r["limit"]), ("call", "ORCL 2026-12-24 100C", 4.5))
        # gain 0.52 x 100.2 x 8% = $416.83 a contract; costs $20 spread + $22 theta
        self.assertEqual(r["candidates"]["call"]["edge"], 374.83)
        # a loss at the stop: 0.52 x 3.2 x 100 + $20 = $186.40; 5% of $10,000 / that = 2; the 8% cap / $450 = 1
        self.assertEqual((r["loss_at_stop_per_contract"], r["contracts"], r["max_loss"]), (186.4, 1, 450.0))

    def test_a_move_inside_implied_takes_the_spread(self):
        r = pick(4.5)
        self.assertEqual((r["choice"], r["key"]), ("spread", "ORCL 2026-12-24 100/105C"))
        self.assertEqual(r["limit"], 2.0)  # net 1.85 x 2.15, the mid
        self.assertIn("doesn't beat implied", r["reason"])
        # the short strike is the listed one nearest 100.2 x 1.045
        self.assertEqual(pick(9.5, account=1e6)["candidates"]["spread"]["key"], "ORCL 2026-12-24 100/110C")

    def test_no_trade_when_nothing_clears_its_cost(self):
        r = pick(0.3)
        self.assertEqual(r["choice"], "none")
        self.assertIn("spread's edge", r["reason"])
        wide = chain(calls=[dict(c, bid=c["bid"] - 1, ask=c["ask"] + 1) for c in chain()["calls"]])
        self.assertEqual(pick(4.5, ch=wide)["choice"], "none")

    def test_thin_options_are_no_trade(self):
        calls = chain()["calls"]
        wide = [dict(c, bid=4.0, ask=5.0) if c["strike"] == 100 else c for c in calls]  # 22% of the mid
        r = pick(8, ch=chain(calls=wide))
        self.assertEqual((r["choice"], r["atm_spread_pct"]), ("none", 22.2))
        self.assertIn("thin options", r["reason"])
        self.assertIn("ORCL 2026-12-24 100C (long leg): spread 22.2% of mid > max 10%", r["reason"])
        low_oi = [dict(c, open_interest=40) for c in calls]
        self.assertIn("open interest 40 < min 100", pick(8, ch=chain(calls=low_oi))["reason"])
        self.assertEqual(pick(8)["choice"], "call")

    def test_missing_open_interest_is_no_trade(self):
        calls = [{k: v for k, v in c.items() if k != "open_interest"} for c in chain()["calls"]]
        r = pick(8, ch=chain(calls=calls))
        self.assertEqual(r["choice"], "none")
        self.assertIn("100C (long leg): open interest missing (min 100)", r["reason"])
        self.assertEqual(r["liquidity_kills"][0]["check"], "open_interest")

    def test_a_stale_quote_is_no_trade(self):
        r = pick(8, ch=with_leg(100, updated_at="2026-12-16T14:40:00Z"))  # 5 minutes old
        self.assertEqual(r["choice"], "none")
        self.assertIn("100C (long leg): quote 300s old > max 120s", r["reason"])
        kill = r["liquidity_kills"][0]
        self.assertEqual((kill["check"], kill["value"], kill["limit"]), ("quote_age_s", 300, 120))
        self.assertEqual(pick(8, ch=with_leg(100, updated_at="2026-12-16T14:43:00Z"))["choice"], "call")  # 120s
        # an offset is honored, no offset means UTC, and a clock a little ahead counts as fresh
        self.assertEqual(pick(8, ch=with_leg(100, updated_at="2026-12-16T09:44:00-05:00"))["choice"], "call")
        self.assertEqual(pick(8, ch=with_leg(100, updated_at="2026-12-16T14:44:00"))["choice"], "call")
        self.assertEqual(pick(8, ch=with_leg(100, updated_at="2026-12-16T14:45:05Z"))["choice"], "call")

    def test_a_missing_quote_time_warns_and_the_pick_goes_on(self):
        for bad in (None, "", "not a time"):
            r = pick(8, ch=with_leg(100, updated_at=bad))
            self.assertEqual(r["choice"], "call")
            self.assertNotIn("liquidity_kills", r)
            w = r["liquidity_warnings"]
            self.assertEqual([(x["leg"], x["check"], x["value"]) for x in w], [("long", "quote_age_s", None)])
            self.assertEqual(w[0]["line"], "ORCL 2026-12-24 100C (long leg): quote time missing or unreadable, "
                                           "age not checked (max 120s)")
        # the spread warns for both legs; the call doesn't warn for a short leg it won't trade
        no_time = chain(calls=[dict(c, updated_at=None) for c in chain()["calls"]])
        r = pick(4.5, ch=no_time)
        self.assertEqual((r["choice"], [x["leg"] for x in r["liquidity_warnings"]]), ("spread", ["long", "short"]))
        self.assertEqual([x["leg"] for x in pick(8, ch=no_time)["liquidity_warnings"]], ["long"])
        self.assertNotIn("liquidity_warnings", pick(8))

    def test_every_failed_check_gets_its_own_line(self):
        r = pick(8, ch=with_leg(100, bid=4.0, ask=5.0, open_interest=10, updated_at="2026-12-16T14:00:00Z"))
        self.assertEqual([k["check"] for k in r["liquidity_kills"]], ["spread_pct", "open_interest", "quote_age_s"])
        self.assertEqual(r["reason"].count("(long leg)"), 3)

    def test_a_thin_short_leg_takes_the_spread_off(self):
        # 4.5% expected: the spread would trade (100/105); a 105 call at 2.00/2.60 is 26% of its mid
        r = pick(4.5, ch=with_leg(105, bid=2.0, ask=2.6))
        self.assertEqual((r["choice"], r["candidates"]["spread"]), ("none", None))
        self.assertIn("thin short leg: ORCL 2026-12-24 105C (short leg): spread 26.1% of mid > max 20%", r["reason"])
        self.assertEqual([(k["leg"], k["check"]) for k in r["liquidity_kills"]], [("short", "spread_pct")])
        self.assertEqual(pick(4.5, ch=with_leg(105, open_interest=None))["choice"], "none")
        self.assertEqual(pick(4.5, ch=with_leg(105, updated_at="2026-12-16T14:30:00Z"))["choice"], "none")
        # within 20% the short leg passes: 2.30/2.70 is 16%
        self.assertEqual(pick(4.5, ch=with_leg(105, bid=2.3, ask=2.7))["liquidity"][-3]["ok"], True)

    def test_a_thin_short_leg_doesnt_stop_the_call(self):
        r = pick(8, ch=with_leg(110, bid=1.0, ask=1.5))  # the 8% target's short strike is 110
        self.assertEqual(r["choice"], "call")
        self.assertNotIn("liquidity_kills", r)
        self.assertFalse(r["liquidity"][3]["ok"])

    def test_no_expected_move_is_no_trade(self):
        r = options.pick(form(), chain(), 100.2, 97, 10000, 8, 3, today=TODAY, now=NOW)
        self.assertEqual((r["choice"], r["reason"]), ("none", "the read has no expected_move_pct"))

    def test_size_zero_when_one_contract_is_over_the_cap(self):
        r = pick(8, account=1500)  # 8% of $1,500 is $120, the call is $450
        self.assertEqual(r["choice"], "none")
        self.assertIn("over the option cap", r["reason"])

    def test_refusals(self):
        with self.assertRaisesRegex(ValueError, "days out"):
            pick(8, ch=chain(expiration="2026-12-18"))
        with self.assertRaisesRegex(ValueError, "below the stock price"):
            pick(8, stop=101)
        with self.assertRaisesRegex(ValueError, "missing iv"):
            pick(8, ch=chain(calls=[{"strike": 100, "bid": 1, "ask": 1.1, "delta": 0.5, "theta": -0.1}]))

    def test_ticks(self):
        self.assertEqual(options.round_up(4.451, options.tick(4.451)), 4.5)
        self.assertEqual(options.round_up(2.041, options.tick(2.041)), 2.05)
        self.assertEqual(options.round_up(1.20, 0.01), 1.2)


class LogAndSummary(unittest.TestCase):
    def test_each_liquidity_kill_and_warning_is_one_row_in_the_liquidity_log(self):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "options.jsonl"
            options.log(pick(8, ch=with_leg(100, open_interest=40, updated_at=None)), "2026-12-16/ORCL", log,
                        now=datetime(2026, 12, 16, 9, 45))
            options.log(pick(8), "2026-12-16/ORCL", log)  # a clean call: no liquidity rows
            rows = [json.loads(x) for x in (Path(d) / "liquidity.jsonl").read_text().splitlines()]
            picks = options.load(log)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0], {"id": "2026-12-16/ORCL", "date": "2026-12-16", "time": "2026-12-16T09:45:00",
                                   "symbol": "ORCL", "kind": "skip", "choice": "none",
                                   "contract": "ORCL 2026-12-24 100C", "leg": "long",
                                   "check": "open_interest", "value": 40, "limit": 100,
                                   "line": "ORCL 2026-12-24 100C (long leg): open interest 40 < min 100"})
        self.assertEqual((rows[1]["kind"], rows[1]["check"], rows[1]["value"]), ("warning", "quote_age_s", None))
        self.assertNotIn("liquidity", picks[0])  # the full check list stays out of the options log
        self.assertEqual((len(picks[0]["liquidity_kills"]), len(picks[0]["liquidity_warnings"])), (1, 1))

    def test_a_warning_on_a_trade_is_logged(self):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "options.jsonl"
            options.log(pick(8, ch=with_leg(100, updated_at=None)), "2026-12-16/ORCL", log)
            rows = [json.loads(x) for x in (Path(d) / "liquidity.jsonl").read_text().splitlines()]
        self.assertEqual([(r["kind"], r["choice"], r["check"]) for r in rows], [("warning", "call", "quote_age_s")])

    def test_summary_joins_the_journal_and_keeps_the_last_pick_per_read(self):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "options.jsonl"
            options.log({**pick(0.3), "symbol": "ORCL"}, "2026-12-16/ORCL", log)
            options.log(pick(8), "2026-12-16/ORCL", log)  # the breakout came later: a call
            options.log({**pick(4.5), "symbol": "NVDA"}, "2026-12-16/NVDA", log)
            journal = [
                {"action": "trade", "symbol": "ORCL", "source": "read:2026-12-16/ORCL", "time": "2026-12-16T09:40:00"},
                {"action": "exit", "symbol": "ORCL", "pnl": 120.0, "time": "2026-12-16T11:00:00"},
            ]
            s = options.summary(options.load(log), journal, today=TODAY)
        self.assertEqual(s["picks"], 2)
        self.assertEqual(s["by_choice"]["call"], {"picks": 1, "traded": 1, "closed": 1, "wins": 1, "pnl": 120.0,
                                                  "mean_expected_pct": 8, "mean_implied_pct": 5.04})
        self.assertEqual((s["by_choice"]["spread"]["picks"], s["by_choice"]["spread"]["traded"]), (1, 0))
        self.assertEqual(s["by_choice"]["none"]["picks"], 0)


if __name__ == "__main__":
    unittest.main()
