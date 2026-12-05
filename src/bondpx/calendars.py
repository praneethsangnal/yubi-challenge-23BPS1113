"""Business-day calendars and roll conventions.

Holidays are always supplied as input data; none are compiled in.
"""

from calendar import isleap
from datetime import date, timedelta

from .schema import InputError, array, obj, parse_date, string

CONVENTIONS = ("UNADJUSTED", "FOLLOWING", "MODIFIED_FOLLOWING", "PRECEDING", "MODIFIED_PRECEDING")
_DAYS = {"MON": 0, "TUE": 1, "WED": 2, "THU": 3, "FRI": 4, "SAT": 5, "SUN": 6}
_ONE = timedelta(days=1)


def month_length(year, month):
    # calendar.monthrange also computes a weekday, which dominated compile time.
    if month == 2:
        return 29 if isleap(year) else 28
    return 30 if month in (4, 6, 9, 11) else 31


def is_end_of_month(d):
    return d.day >= 28 and d.day == month_length(d.year, d.month)


def add_months(d, n, eom=False):
    """Shift by n months, clipping to month length. With eom, month ends stay month ends."""
    total = d.year * 12 + d.month - 1 + n
    year, month = divmod(total, 12)
    month += 1
    if not 1 <= year <= 9999:
        raise InputError("date arithmetic out of range")
    day = d.day
    if eom and is_end_of_month(d):
        day = month_length(year, month)
    elif day > 28:
        day = min(day, month_length(year, month))
    return date(year, month, day)


class Calendar:
    """Immutable set of weekend days and holidays."""

    def __init__(self, weekend=("SAT", "SUN"), holidays=()):
        try:
            self.weekend = frozenset(_DAYS[str(w).upper()] for w in weekend)
        except KeyError as exc:
            raise InputError(f"calendar: unknown weekday {exc}") from None
        if len(self.weekend) == 7:
            raise InputError("calendar: every weekday is a weekend")
        self.holidays = frozenset(holidays)

    @classmethod
    def from_dict(cls, doc, name):
        obj(doc, name, optional=("weekend", "holidays"))
        weekend = [string(w, f"{name}.weekend") for w in array(doc.get("weekend"), f"{name}.weekend", 7)]
        holidays = [parse_date(h, f"{name}.holidays") for h in array(doc.get("holidays"), f"{name}.holidays", 20000)]
        return cls(weekend or ("SAT", "SUN"), holidays)

    def is_business_day(self, d):
        return d.weekday() not in self.weekend and d not in self.holidays

    def _roll(self, d, step):
        while not self.is_business_day(d):
            d += step
        return d

    def adjust(self, d, convention):
        if convention == "UNADJUSTED":
            return d
        step = _ONE if convention.endswith("FOLLOWING") else -_ONE
        out = self._roll(d, step)
        if convention.startswith("MODIFIED") and out.month != d.month:
            out = self._roll(d, -step)
        return out

    def add_business_days(self, d, n):
        for _ in range(n):
            d = self._roll(d + _ONE, _ONE)
        return d


WEEKENDS_ONLY = Calendar()
