"""The New York Stock Exchange's calendar: which days it trades, when it closes, and counting sessions.

Holidays and half days are worked out from the exchange's rules, so nothing has to be updated each year. A one-off
closure (a day of mourning, a storm) isn't known here: a hold that spans one ends a session early.
"""

from datetime import date, datetime, timedelta
from functools import lru_cache

CLOSE, EARLY_CLOSE = "16:00", "13:00"  # ET


def _nth(year: int, month: int, weekday: int, n: int) -> date:
    """The n-th `weekday` (Monday 0) of a month."""
    first = date(year, month, 1)
    return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))


def _good_friday(year: int) -> date:
    """Two days before Easter (the anonymous Gregorian algorithm)."""
    a, b, c = year % 19, year // 100, year % 100
    d = (19 * a + b - b // 4 - (b - (b + 8) // 25 + 1) // 3 + 15) % 30
    e = (32 + 2 * (b % 4) + 2 * (c // 4) - d - c % 4) % 7
    m = (a + 11 * d + 22 * e) // 451
    month, day = divmod(d + e - 7 * m + 114, 31)
    return date(year, month, day + 1) - timedelta(days=2)


def _observed(day: date) -> date:
    """A holiday on a Saturday is kept on Friday, one on a Sunday on Monday."""
    return day + timedelta(days={5: -1, 6: 1}.get(day.weekday(), 0))


@lru_cache(maxsize=None)
def holidays(year: int) -> frozenset[date]:
    """The weekdays the exchange is closed in `year`."""
    new_year = date(year, 1, 1)  # on a Saturday it isn't made up: December 31 trades
    last_may = date(year, 5, 31)
    days = {_nth(year, 1, 0, 3), _nth(year, 2, 0, 3), _good_friday(year),
            last_may - timedelta(days=last_may.weekday()), _observed(date(year, 6, 19)), _observed(date(year, 7, 4)),
            _nth(year, 9, 0, 1), _nth(year, 11, 3, 4), _observed(date(year, 12, 25))}
    if new_year.weekday() != 5:
        days.add(_observed(new_year))
    return frozenset(days)


def is_session(day: date) -> bool:
    """Whether the exchange trades on `day`."""
    return day.weekday() < 5 and day not in holidays(day.year)


def close_time(day: date) -> str:
    """When `day`'s session closes, HH:MM ET: 13:00 on the half days (July 3, the day after Thanksgiving, December 24)."""
    half = (day.month, day.day) in ((7, 3), (12, 24)) or day == _nth(day.year, 11, 3, 4) + timedelta(days=1)
    return EARLY_CLOSE if half else CLOSE


def minutes_to_close(now: datetime) -> float:
    """Minutes from `now` (ET) to today's close; negative after it."""
    h, m = map(int, close_time(now.date()).split(":"))
    return (now.replace(hour=h, minute=m, second=0, microsecond=0) - now).total_seconds() / 60


def after(day: date, n: int) -> date:
    """The n-th session after `day`."""
    while n:
        day += timedelta(days=1)
        n -= is_session(day)
    return day


def before(day: date) -> date:
    """The last session before `day`."""
    day -= timedelta(days=1)
    while not is_session(day):
        day -= timedelta(days=1)
    return day


def between(start: date, end: date) -> int:
    """Sessions after `start` through `end`: how long something bought at `start`'s close has been held."""
    return sum(is_session(start + timedelta(days=i)) for i in range(1, (end - start).days + 1))
