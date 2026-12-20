import unittest
from datetime import date, datetime
from unittest import mock

import pandas as pd

from fineprint import market


def ticker(cal_date, reported_eps):
    """A stand-in yfinance Ticker: the calendar's next date, and get_earnings_dates with one row for that date."""
    t = mock.Mock()
    t.calendar = {"Earnings Date": [cal_date]}
    idx = pd.DatetimeIndex([datetime(cal_date.year, cal_date.month, cal_date.day, 2)])
    t.get_earnings_dates.return_value = pd.DataFrame({"Reported EPS": [reported_eps]}, index=idx)
    return t


class NextEarnings(unittest.TestCase):
    today = date(2026, 10, 15)

    def run_with(self, t):
        with mock.patch.object(market.yf, "Ticker", return_value=t):
            return market.next_earnings("TSM", today=self.today)

    def test_report_out_this_morning_is_past(self):
        self.assertIsNone(self.run_with(ticker(self.today, 4.60)))

    def test_report_due_later_today_is_kept(self):
        self.assertEqual(self.run_with(ticker(self.today, float("nan"))), self.today)

    def test_future_report_is_kept(self):
        self.assertEqual(self.run_with(ticker(date(2026, 10, 20), float("nan"))), date(2026, 10, 20))

    def test_failed_lookup_keeps_the_date(self):
        t = ticker(self.today, 4.60)
        t.get_earnings_dates.side_effect = RuntimeError("Yahoo down")
        self.assertEqual(self.run_with(t), self.today)


def alpaca_payload(*bars):
    import json
    return json.dumps({"bars": [{"t": t, "o": 1, "h": h, "l": l, "c": c, "v": 100} for t, h, l, c in bars]}).encode()


class DayBars(unittest.TestCase):
    day = date(2025, 6, 2)
    keys = {"ALPACA_API_KEY_ID": "id", "ALPACA_API_SECRET_KEY": "secret"}

    def setUp(self):
        patcher = mock.patch("fineprint.news.load_env")  # never read the developer's own .env
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_alpaca_bars_in_et_from_the_sip_feed(self):
        seen = {}

        def get(url, headers):
            seen.update(url=url, headers=headers)
            return alpaca_payload(("2025-06-02T13:30:00Z", 10.0, 9.5, 9.7), ("2025-06-02T13:31:00Z", 9.9, 9.4, 9.5))

        with mock.patch.dict("os.environ", self.keys):
            rows = market.alpaca_day_bars("gtlb", self.day, get=get)
        self.assertEqual([r["start"].strftime("%H:%M") for r in rows], ["09:30", "09:31"])
        self.assertEqual((rows[1]["high"], rows[1]["low"], rows[1]["close"]), (9.9, 9.4, 9.5))
        self.assertIn("/stocks/GTLB/bars?", seen["url"])
        self.assertIn("feed=sip", seen["url"])
        self.assertIn("timeframe=1Min", seen["url"])
        self.assertEqual(seen["headers"]["APCA-API-KEY-ID"], "id")

    def test_a_running_session_stops_short_of_the_delay(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo

        et = ZoneInfo("America/New_York")
        urls = []
        with mock.patch.dict("os.environ", self.keys):
            market.alpaca_day_bars("GTLB", self.day, get=lambda u, h: urls.append(u) or b"{}",
                                   now=datetime(2025, 6, 2, 13, 0, tzinfo=et))
            self.assertIn("end=2025-06-02T12%3A44%3A00-04%3A00", urls[0])
            self.assertEqual(market.alpaca_day_bars("GTLB", self.day, get=lambda u, h: 1 / 0,
                                                    now=datetime(2025, 6, 2, 9, 40, tzinfo=et)), [])

    def test_alpaca_needs_keys(self):
        with mock.patch.dict("os.environ", {}, clear=True), self.assertRaises(ValueError):
            market.alpaca_day_bars("GTLB", self.day, get=lambda *a: b"{}")

    def test_falls_back_to_yahoo_without_keys_or_bars(self):
        yahoo = [{"start": None, "high": 1.0, "low": 1.0, "close": 1.0, "volume": 0.0}]
        with mock.patch.object(market, "yahoo_day_bars", return_value=yahoo) as y:
            with mock.patch.dict("os.environ", {}, clear=True):
                self.assertEqual(market.day_bars("GTLB", self.day), yahoo)
            with mock.patch.object(market, "alpaca_day_bars", return_value=[]):
                self.assertEqual(market.day_bars("GTLB", self.day), yahoo)
            self.assertEqual(y.call_count, 2)

    def test_alpaca_wins_when_it_has_the_day(self):
        alpaca = [{"start": None, "high": 2.0, "low": 2.0, "close": 2.0, "volume": 0.0}]
        with mock.patch.object(market, "alpaca_day_bars", return_value=alpaca),                 mock.patch.object(market, "yahoo_day_bars") as y:
            self.assertEqual(market.day_bars("GTLB", self.day), alpaca)
        y.assert_not_called()


def daily(n, first=date(2026, 10, 1), step=1.0):
    """n daily bars from `first`, each `step` higher than the last (a DataFrame like Yahoo's history)."""
    idx = pd.DatetimeIndex([datetime(first.year, first.month, first.day) + pd.Timedelta(days=i) for i in range(n)],
                           tz="America/New_York")
    closes = [100.0 + i * step for i in range(n)]
    return pd.DataFrame({"High": [c + 1 for c in closes], "Low": [c - 1 for c in closes], "Close": closes}, index=idx)


class Trend(unittest.TestCase):
    def test_uses_only_bars_before_the_reads_day(self):
        h = daily(60)  # Oct 1 .. Nov 29
        t = market.trend("ORCL", date(2026, 11, 20), history=lambda s: h)
        self.assertEqual(t["as_of"], "2026-11-19")
        self.assertEqual(t["close"], 149.0)
        self.assertEqual(t["atr14"], 2.0)
        self.assertAlmostEqual(t["atr_pct"], 1.34)
        self.assertGreater(t["adx14"], 25)
        self.assertGreater(t["plus_di14"], t["minus_di14"])
        self.assertNotIn("missing", t)

    def test_too_few_bars_or_a_failed_lookup_is_logged_not_raised(self):
        short = market.trend("NEW", date(2026, 12, 1), history=lambda s: daily(10))
        self.assertIn("10 daily bars", short["missing"])

        def boom(symbol):
            raise ConnectionError("yahoo down")
        failed = market.trend("ORCL", date(2026, 12, 1), history=boom)
        self.assertIn("yahoo down", failed["missing"])
        self.assertNotIn("adx14", failed)


if __name__ == "__main__":
    unittest.main()
