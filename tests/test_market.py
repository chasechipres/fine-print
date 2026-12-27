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


class Prices(unittest.TestCase):
    def history(self, frame):
        return mock.patch.object(market.yf, "Ticker", return_value=mock.Mock(history=mock.Mock(return_value=frame)))

    def test_daily_keeps_the_split_and_drops_half_empty_days(self):
        idx = pd.DatetimeIndex(["2026-12-01", "2026-12-02"], tz="America/New_York")
        frame = pd.DataFrame({"Open": [10, 11], "Low": [9, 10], "Close": [10, float("nan")], "Adj Close": [9.5, 11],
                              "Volume": [100, 100], "Stock Splits": [2.0, 0]}, index=idx)
        with self.history(frame):
            self.assertEqual(market.daily("X", date(2026, 12, 1)), {
                "2026-12-01": {"open": 10.0, "low": 9.0, "close": 10.0, "adj": 9.5, "volume": 100.0, "split": 2.0}})
        with self.history(pd.DataFrame()):
            self.assertEqual(market.daily("X", date(2026, 12, 1)), {})

    def test_last_is_none_when_yahoo_fails(self):
        with mock.patch.object(market.yf, "Ticker", side_effect=ConnectionError):
            self.assertIsNone(market.last("X"))


if __name__ == "__main__":
    unittest.main()
