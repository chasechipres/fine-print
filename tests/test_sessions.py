import unittest
from datetime import date, datetime

from fineprint import sessions


class Calendar(unittest.TestCase):
    def test_nyse_holidays(self):  # the exchange's published dates
        self.assertEqual({d.isoformat() for d in sessions.holidays(2026)}, {
            "2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25", "2026-06-19", "2026-07-03",
            "2026-09-07", "2026-11-26", "2026-12-25"})
        self.assertEqual({d.isoformat() for d in sessions.holidays(2027)}, {
            "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31", "2027-06-18", "2027-07-05",
            "2027-09-06", "2027-11-25", "2027-12-24"})
        self.assertTrue(sessions.is_session(date(2027, 12, 31)))  # New Year 2028 is a Saturday: not made up

    def test_half_days_and_counting(self):
        self.assertEqual(sessions.close_time(date(2026, 11, 27)), "13:00")
        self.assertEqual(sessions.minutes_to_close(datetime(2026, 12, 24, 12, 0)), 60)
        self.assertEqual(sessions.after(date(2026, 12, 24), 1), date(2026, 12, 28))
        self.assertEqual(sessions.before(date(2026, 12, 28)), date(2026, 12, 24))
        self.assertEqual(sessions.between(date(2026, 12, 24), date(2026, 12, 28)), 1)


if __name__ == "__main__":
    unittest.main()
