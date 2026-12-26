"""Tests for the strategy books (books.py) and the dealer gamma snapshot (dealergamma.py)."""

import json
import math
import random
import shutil
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from zoneinfo import ZoneInfo

import pandas as pd

from fineprint import books, dealergamma, market, quant

from tests.test_reads import form

ET = ZoneInfo("America/New_York")


def weekdays(first: date, n: int) -> list[str]:
    out = []
    while len(out) < n:
        if first.weekday() < 5:
            out.append(first.isoformat())
        first += timedelta(days=1)
    return out


DAYS = weekdays(date(2026, 9, 1), 120)
D0 = 70  # the first logged session
FLAT = {d: 100.0 for d in DAYS}


def read(sym, day, **kw):
    return {**form(ticker=sym, **{"gap_pct": 6.0, **kw}), "id": f"{day}/{sym}", "saved": f"{day}T08:55:00"}


def at(day: str, hhmm: str = "16:30") -> datetime:
    return datetime.fromisoformat(f"{day}T{hhmm}").replace(tzinfo=ET)


def minute_bars(day, to_1529: float, to_close: float, end="15:59"):
    """SPY minute bars at three levels: through 15:29, at 15:30, and the last bar."""
    t = datetime.fromisoformat(f"{day}T{{}}".format("15:25")).replace(tzinfo=ET)
    out = []
    while t.strftime("%H:%M") <= end:
        hhmm = t.strftime("%H:%M")
        out.append({"start": t, "close": to_close if hhmm == end else to_1529})
        t += timedelta(minutes=1)
    return out


class Calls(unittest.TestCase):
    def test_drift_takes_a_3_the_breakout_gate_refuses(self):
        self.assertTrue(books.is_drift(read("A", DAYS[0], catalyst_type="guidance", materiality=3)))
        self.assertFalse(books.is_drift(read("A", DAYS[0], catalyst_type="guidance", materiality=2)))
        self.assertFalse(books.is_drift(read("A", DAYS[0], materiality=5, gap_fits_news="over")))
        broken = {"verdict": "broken", "notes": "old news"}
        self.assertFalse(books.is_drift(read("A", DAYS[0], materiality=5, challenge=broken)))

    def test_the_other_gappers_are_the_control_and_late_or_gap_down_reads_are_neither(self):
        d = DAYS[0]
        late = {**read("LATE", d), "saved": f"{DAYS[1]}T08:00:00"}
        got = books.read_calls(d, [read("GOOD", d), read("NOISE", d, materiality=1), late,
                                   read("DOWN", d, gap_pct=-12.0), read("NOGAP", d, gap_pct=None)])
        self.assertEqual([c["symbol"] for c in got["drift"]], ["GOOD"])
        self.assertEqual([c["symbol"] for c in got["drift_control"]], ["NOISE"])

    def test_a_drop_is_bought_at_the_first_close_after_it_was_logged(self):
        a, b, c = DAYS[:3]
        rows = [{"date": a, "at": at(a, "16:20").isoformat(), "symbol": "X", "move_pct": -15.0, "news": "none"},
                {"date": a, "at": at(a, "15:40").isoformat(), "symbol": "Y", "move_pct": -11.0, "news": "found"}]
        self.assertEqual(books.drop_calls(DAYS[0], b, rows)["bounce"][0]["symbol"], "X")
        self.assertEqual(books.drop_calls(DAYS[0], b, rows)["bounce_control"], [])  # Y was a's own close
        self.assertEqual(books.drop_calls(b, c, rows)["bounce"], [])

    def test_add_drop_refuses_what_it_cannot_trust(self):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "drops.jsonl"
            now = at(DAYS[0])
            books.add_drop("abc", -12.5, "none", "no filing, no headline", now, log=log)
            for args in (("ABC", -12.5, "none", "again"), ("DEF", -9.0, "none", "small"), ("DEF", 12.0, "none", "up"),
                         ("DEF", -12.0, "found", "a downgrade, no source"), ("DEF", -12.0, "none", " "),
                         ("../X", -12.0, "none", "path"), ("DEF", float("nan"), "none", "nan")):
                with self.assertRaises(ValueError, msg=args):
                    books.add_drop(*args, now, log=log)
            self.assertEqual(json.loads(log.read_text())["symbol"], "ABC")


class HoldDay(unittest.TestCase):
    def go(self, closes, days, calls):
        prev, out = None, []
        for d in days:
            prev = books.hold_day(prev, d, calls.get(d, []), closes)
            out.append(prev)
        return out

    def call(self, s, score=4, move=5.0):
        return {"symbol": s, "id": f"x/{s}", "score": score, "move": move}

    def test_buys_a_slot_and_sells_after_the_hold(self):
        days = DAYS[:books.HOLD + 2]
        px = {d: 50.0 for d in days}
        px.update({d: 55.0 for d in days[1:]})
        spy = {d: 100.0 for d in days} | {d: 102.0 for d in days[5:]}
        rows = self.go({"SPY": spy, "A": px}, days, {days[0]: [self.call("A")]})
        self.assertAlmostEqual(rows[0]["equity"], 10_000 - 500 * 0.0025)
        self.assertAlmostEqual(rows[1]["equity"], 9_500 + 500 * 0.9975 * 1.1)
        self.assertEqual(rows[books.HOLD - 1]["closed"], [])
        sold = rows[books.HOLD]["closed"][0]
        self.assertEqual((sold["symbol"], sold["days"]), ("A", books.HOLD))
        self.assertAlmostEqual(sold["pct"], (0.9975 * 1.1 * 0.9975 - 1) * 100, places=2)
        self.assertAlmostEqual(sold["vs_spy_pct"], sold["pct"] - 2.0, places=2)
        self.assertEqual(rows[-1]["positions"], [])
        self.assertAlmostEqual(rows[-1]["cash"], rows[-1]["equity"])

    def test_best_calls_first_and_every_skip_has_a_reason(self):
        d = DAYS[0]
        closes = {"SPY": FLAT, **{s: FLAT for s in "ABCDE"}}
        row = self.go(closes, [d], {d: [self.call("A", 3), self.call("B", 5), self.call("C", 4, 4.0),
                                        self.call("D", 4, 9.0), self.call("NOPX", 5)]})[0]
        self.assertEqual(row["opened"], ["B", "D", "C"])
        self.assertEqual(row["skipped"], {"no_price": ["NOPX"], "day_full": ["A"]})

    def test_never_doubles_up_or_goes_past_its_slots(self):
        names = [f"S{i}" for i in range(30)]
        closes = {"SPY": FLAT, **{s: FLAT for s in names}}
        calls = {d: [self.call(s) for s in names[3 * i:3 * i + 3]] + [self.call("S0")] for i, d in enumerate(DAYS[:8])}
        rows = self.go(closes, DAYS[:8], calls)
        self.assertEqual(len(rows[-1]["positions"]), books.SLOTS)
        self.assertEqual(rows[1]["skipped"]["held"], ["S0"])
        self.assertIn("book_full", rows[-1]["skipped"])
        self.assertGreaterEqual(rows[-1]["cash"], 0)

    def test_a_missing_day_is_caught_up_by_the_next_price(self):
        days = DAYS[:3]
        rows = self.go({"SPY": FLAT, "A": {days[0]: 10.0, days[2]: 5.0}}, days, {days[0]: [self.call("A")]})
        self.assertEqual(rows[1]["no_price"], ["A"])
        self.assertAlmostEqual(rows[2]["equity"], 9_500 + 500 * 0.9975 * 0.5)

    def test_a_stock_that_stops_trading_is_closed_in_the_end(self):
        n = books.HOLD + books.STALE_EXIT + 1
        rows = self.go({"SPY": FLAT, "A": {DAYS[0]: 10.0}}, DAYS[:n], {DAYS[0]: [self.call("A")]})
        self.assertEqual(rows[-2]["closed"], [])
        self.assertEqual(rows[-1]["closed"][0]["stale_since"], DAYS[0])


class GammaBook(unittest.TestCase):
    prev = {"equity": 10_000.0, "exposure": 0.0}

    def test_follows_the_day_into_the_close(self):
        up = books.last_half_hour(minute_bars(DAYS[0], 101.0, 101.5), 0.015)  # 100 -> 101 -> 101.5
        self.assertEqual(up["side"], 1)
        self.assertAlmostEqual(up["pct"], 0.5 / 101 * 100)
        down = books.last_half_hour(minute_bars(DAYS[0], 99.0, 99.5), -0.005)  # 100 -> 99 -> 99.5: short, and wrong
        self.assertEqual(down["side"], -1)
        self.assertLess(down["pct"], 0)

    def test_no_trade_without_a_full_session(self):
        self.assertIsNone(books.last_half_hour(minute_bars(DAYS[0], 1, 1, end="15:43"), 0.0))
        self.assertIsNone(books.last_half_hour([], 0.0))

    def test_only_on_its_own_sign(self):
        trade = {"side": 1, "pct": 0.5}
        won = books.gamma_day(self.prev, "negative", "negative", trade)
        self.assertAlmostEqual(won["ret"], 0.005 - 0.0002)
        for sign, prev in (("positive", self.prev), (None, self.prev), ("negative", None)):
            self.assertEqual(books.gamma_day(prev, sign, "negative", trade)["ret"], 0.0)

    def test_net_gamma_sign_and_missing_data(self):
        day = date(2026, 12, 28)

        def opt(kind, oi, iv=0.15, exp="2027-01-08"):
            return {"expiry": exp, "type": kind, "strike": 100.0, "iv": iv, "oi": oi}

        self.assertEqual(dealergamma.net_gamma(100, [opt("call", 10), opt("put", 30)], day)["sign"], "negative")
        self.assertEqual(dealergamma.net_gamma(100, [opt("call", 30), opt("put", 10)], day)["sign"], "positive")
        gone = [opt("call", 30), opt("put", 900, exp="2026-12-28"), opt("put", 900, exp="2027-06-18"),
                opt("put", float("nan"))]
        self.assertEqual(dealergamma.net_gamma(100, gone, day)["sign"], "positive")
        self.assertIn("missing", dealergamma.net_gamma(100, [opt("call", 10), opt("put", 90, iv=0.00001)], day))
        self.assertIn("missing", dealergamma.net_gamma(100, [], day))

    def test_gamma_formula(self):
        # at the money, one year, 20% vol: N'(0.1) / (100 x 0.2)
        self.assertAlmostEqual(dealergamma.bs_gamma(100, 100, 0.2, 1), math.exp(-0.005) / math.sqrt(2 * math.pi) / 20)

    def test_snapshot_once_a_day_after_the_close_and_failures_are_not_kept(self):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "gamma.jsonl"
            chain = [{"expiry": DAYS[5], "type": "put", "strike": 100.0, "iv": 0.2, "oi": 5}]

            def boom(*a):
                raise OSError("down")

            with self.assertRaises(ValueError):
                dealergamma.snapshot(at(DAYS[0], "15:59"), lambda *a: (100.0, chain), log)
            self.assertIn("missing", dealergamma.snapshot(at(DAYS[0]), boom, log))
            self.assertEqual(dealergamma.snapshot(at(DAYS[0]), lambda *a: (100.0, chain), log)["sign"], "negative")
            self.assertTrue(dealergamma.snapshot(at(DAYS[0]), boom, log)["already_logged"])
            self.assertEqual(len(dealergamma.load(log)), 1)


class Feeds(unittest.TestCase):
    """The Yahoo calls, on frames shaped like yfinance's."""

    def test_chain_keeps_the_expiries_in_range(self):
        day = date(2026, 12, 28)
        frame = pd.DataFrame({"strike": [500.0], "impliedVolatility": [0.2], "openInterest": [7], "bid": [1.0]})
        asked = []

        class Ticker:
            options = ("2026-12-28", "2026-12-30", "2027-06-18")

            def __init__(self, symbol):
                pass

            def history(self, **kw):
                return pd.DataFrame({"Close": [690.0, 691.5]})

            def option_chain(self, exp):
                asked.append(exp)
                return SimpleNamespace(calls=frame, puts=frame)

        with mock.patch("yfinance.Ticker", Ticker):
            spot, rows = dealergamma.yahoo_chain("SPY", day)
        self.assertEqual((spot, asked), (691.5, ["2026-12-30"]))
        self.assertEqual(rows[1], {"expiry": "2026-12-30", "type": "put", "strike": 500.0, "iv": 0.2, "oi": 7.0})

    def test_daily_closes_by_day(self):
        idx = pd.DatetimeIndex(["2026-12-23", "2026-12-24"], tz="America/New_York")
        with mock.patch("yfinance.Ticker") as t:
            t.return_value.history.return_value = pd.DataFrame({"Close": [1.0, float("nan")]}, index=idx)
            self.assertEqual(market.daily_closes("SPY", date(2026, 12, 1)), {"2026-12-23": 1.0})
            t.return_value.history.return_value = pd.DataFrame()
            self.assertEqual(market.daily_closes("SPY", date(2026, 12, 1)), {})

    def test_minute_bars_go_through_the_close(self):
        cut, full = minute_bars(DAYS[0], 1, 1, end="15:44"), minute_bars(DAYS[0], 1, 1)
        with mock.patch.object(market, "day_bars", return_value=cut), \
                mock.patch.object(market, "yahoo_day_bars", return_value=full):
            self.assertEqual(market.full_day_bars("SPY", date(2026, 9, 1)), full)


class Steady(unittest.TestCase):
    def test_holds_less_when_spy_is_wilder_and_never_borrows(self):
        def series(move):
            px, out = 100.0, {}
            for i, d in enumerate(DAYS[:40]):
                px *= 1 + (move if i % 2 else -move)
                out[d] = px
            return out

        self.assertEqual(books.steady_weight(series(0.001), DAYS[39]), 1.0)
        wild = books.steady_weight(series(0.02), DAYS[39])
        self.assertAlmostEqual(wild, 0.10 / (0.02 * math.sqrt(20 / 19) * math.sqrt(252)), places=3)

    def test_today_cannot_move_todays_weight(self):
        spy = {d: 100.0 + i % 3 for i, d in enumerate(DAYS[:40])}
        crash = {**spy, DAYS[39]: 50.0}
        self.assertEqual(books.steady_weight(spy, DAYS[39]), books.steady_weight(crash, DAYS[39]))

    def test_earns_yesterdays_weight(self):
        spy = {d: 100.0 + i % 3 for i, d in enumerate(DAYS[:40])}
        row = books.steady_day({"equity": 10_000.0, "exposure": 0.5}, DAYS[39], 0.02, spy)
        self.assertAlmostEqual(row["ret"], 0.01, places=4)


class Run(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.prices = {"SPY": {d: 100.0 + (i % 5) for i, d in enumerate(DAYS)},
                       "GOOD": {d: 10.0 + i / 10 for i, d in enumerate(DAYS)}, "NOISE": FLAT, "FELL": FLAT}
        self.bars = lambda s, d: minute_bars(d.isoformat(), 101.0, 101.5)

    def save(self, r):
        p = self.dir / "reads" / f"{r['id']}.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(r))

    def daily(self, symbol, first):
        if symbol not in self.prices:
            raise OSError("no such symbol")
        return {d: c for d, c in self.prices[symbol].items() if d >= first.isoformat()}

    def go(self, now, **kw):
        return books.run(now, daily=self.daily, minutes=lambda s, d: self.bars(s, d), log=self.dir / "books.jsonl",
                         drops=self.dir / "drops.jsonl", gamma=self.dir / "gamma.jsonl", root=self.dir / "reads", **kw)

    def rows(self, book):
        return [r for r in books.load(self.dir / "books.jsonl") if r["book"] == book]

    def gamma(self, day, sign):
        with (self.dir / "gamma.jsonl").open("a") as f:
            f.write(json.dumps({"date": day, "sign": sign}) + "\n")

    def test_starts_today_and_logs_each_session_once(self):
        self.save(read("OLD", DAYS[D0 - 5]))
        self.save(read("GOOD", DAYS[D0]))
        self.save(read("NOISE", DAYS[D0], materiality=1))
        out = self.go(at(DAYS[D0]))
        self.assertEqual([d["date"] for d in out["logged"]], [DAYS[D0]])  # no backfill
        self.assertEqual(self.rows("drift")[0]["opened"], ["GOOD"])
        self.assertEqual(self.rows("drift_control")[0]["opened"], ["NOISE"])
        self.assertEqual(self.go(at(DAYS[D0]))["logged"], [])
        self.assertEqual(len(books.load(self.dir / "books.jsonl")), len(books.BOOKS))

    def test_waits_for_the_close(self):
        self.go(at(DAYS[D0]))
        self.assertEqual(self.go(at(DAYS[D0 + 1], "15:00"))["logged"], [])
        self.assertEqual(len(self.go(at(DAYS[D0 + 1], "16:10"))["logged"]), 1)

    def test_missed_days_are_filled_in_and_match_daily_runs(self):
        books.add_drop("FELL", -20.0, "none", "nothing found", at(DAYS[D0]), log=self.dir / "drops.jsonl")
        self.save(read("GOOD", DAYS[D0 + 1]))
        self.save(read("GHOST", DAYS[D0 + 1], materiality=5))
        for d in DAYS[D0:D0 + 4]:
            self.gamma(d, "negative")
        self.go(at(DAYS[D0]))
        self.assertEqual(len(self.go(at(DAYS[D0 + 4]))["logged"]), 4)
        late = {b: self.rows(b) for b in books.BOOKS}
        (self.dir / "books.jsonl").unlink()
        for d in DAYS[D0:D0 + 5]:
            out = self.go(at(d))
        self.assertEqual({b: self.rows(b) for b in books.BOOKS}, late)
        self.assertEqual(late["bounce"][1]["opened"], ["FELL"])
        self.assertEqual(late["drift"][1]["skipped"], {"no_price": ["GHOST"]})
        self.assertEqual(len(late["gamma"][1]["closed"]), 1)
        self.assertEqual(late["gamma_control"][1]["closed"], [])
        self.assertNotIn("price_lookup_failed", out)

    def test_waits_when_todays_last_minutes_are_missing_then_moves_on(self):
        self.go(at(DAYS[D0]))
        self.gamma(DAYS[D0], "negative")
        self.bars = lambda s, d: minute_bars(d.isoformat(), 101.0, 101.5, end="15:50")
        self.assertIn("waiting", self.go(at(DAYS[D0 + 1])))
        self.assertEqual(len(self.go(at(DAYS[D0 + 2]))["logged"]), 2)  # no snapshot on D0+1: nothing to wait for
        self.assertIn("minute bars", self.rows("gamma")[1]["note"])

    def test_no_spy_prices_logs_nothing(self):
        self.prices["SPY"] = {}
        self.assertEqual(self.go(at(DAYS[D0]))["logged"], [])
        del self.prices["SPY"]  # the lookup raises
        self.assertIn("try again", self.go(at(DAYS[D0]))["note"])


class Summary(unittest.TestCase):
    def rows(self, n, edge, seed=1):
        rng, out = random.Random(seed), []
        eq = {b: 10_000.0 for b in books.BOOKS}
        for i in range(n):
            spy = rng.gauss(0.0004, 0.01)
            for b in books.BOOKS:
                r = 0.5 * spy + rng.gauss(edge if b == "drift" else 0.0, 0.002)
                eq[b] *= 1 + r
                closed = [{"pct": 3.0 if b == "drift" else 1.0, "vs_spy_pct": 2.0 if b == "drift" else 0.5}] if i % 5 == 0 else []
                out.append({"date": f"d{i:03}", "book": b, "spy_ret": spy, "ret": r, "equity": eq[b], "closed": closed})
        return out

    def test_no_verdict_early_then_a_real_edge_shows(self):
        self.assertIn("too early", books.summary(self.rows(30, 0.002))["books"]["drift"]["verdict"])
        s = books.summary(self.rows(250, 0.002))
        self.assertEqual(s["books"]["drift"]["verdict"], "beats SPY by more than luck")
        self.assertAlmostEqual(s["books"]["drift"]["beta"], 0.5, delta=0.05)
        self.assertNotEqual(s["books"]["bounce"]["verdict"], "beats SPY by more than luck")
        self.assertEqual(s["picks_vs_control"]["drift"]["edge_pct_a_trade"], 1.5)
        self.assertEqual(s["t_bar"], round(quant.tries_bar(4), 2))

    def test_holding_spy_is_not_an_edge(self):
        rng = random.Random(3)
        spy = [rng.gauss(0.001, 0.01) for _ in range(100)]
        a = books.alpha(spy, spy)
        self.assertEqual((a["beta"], a["alpha_year_pct"]), (1.0, 0.0))

    def test_empty_and_counts(self):
        self.assertEqual(books.summary([])["days"], 0)
        self.assertEqual(books.counts(self.rows(3, 0))["drift book"], 3)
        self.assertEqual(len(books.counts([])), len(books.STRATEGIES))


if __name__ == "__main__":
    unittest.main()
