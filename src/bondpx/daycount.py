"""ISDA 2006 / ICMA / SIA day-count fractions."""

from calendar import isleap
from dataclasses import dataclass
from datetime import date

from .calendars import add_months, is_end_of_month

NAMES = ("ACT/360", "ACT/365F", "ACT/ACT-ISDA", "ACT/ACT-ICMA", "30/360", "30U/360", "30E/360", "30E/360-ISDA")


@dataclass(frozen=True, slots=True)
class Context:
    """Schedule facts some conventions need.

    The ACT/ACT ICMA quasi-coupon grid is date k = anchor shifted by k*months.
    """

    anchor: date | None = None
    months: int = 0
    frequency: int = 0
    eom: bool = False
    maturity: date | None = None


def fraction(convention, start, end, ctx=Context()):
    """Year fraction from start to end; zero when end <= start."""
    if end <= start:
        return 0.0
    if convention == "ACT/360":
        return (end - start).days / 360
    if convention == "ACT/365F":
        return (end - start).days / 365
    if convention == "ACT/ACT-ISDA":
        return _act_act_isda(start, end)
    if convention == "ACT/ACT-ICMA":
        return _act_act_icma(start, end, ctx)
    d1, d2 = start.day, end.day
    if convention == "30/360":  # ISDA 2006 4.16(f), bond basis
        if d1 == 31:
            d1 = 30
        if d2 == 31 and d1 == 30:
            d2 = 30
    elif convention == "30U/360":  # SIA, with end-of-February rules
        start_feb_end = start.month == 2 and is_end_of_month(start)
        if start_feb_end and end.month == 2 and is_end_of_month(end):
            d2 = 30
        if start_feb_end:
            d1 = 30
        if d2 == 31 and d1 >= 30:
            d2 = 30
        if d1 == 31:
            d1 = 30
    elif convention == "30E/360":
        d1, d2 = min(d1, 30), min(d2, 30)
    elif convention == "30E/360-ISDA":
        if is_end_of_month(start):
            d1 = 30
        if is_end_of_month(end) and not (end == ctx.maturity and end.month == 2):
            d2 = 30
    else:
        raise ValueError(f"unknown day count {convention!r}")
    return (360 * (end.year - start.year) + 30 * (end.month - start.month) + d2 - d1) / 360


def _act_act_isda(start, end):
    def year_length(y):
        return 366 if isleap(y) else 365

    if start.year == end.year:
        return (end - start).days / year_length(start.year)
    head = (date(start.year + 1, 1, 1) - start).days / year_length(start.year)
    tail = (end - date(end.year, 1, 1)).days / year_length(end.year)
    return head + (end.year - start.year - 1) + tail


def _act_act_icma(start, end, ctx):
    """Sum overlap/(period days * frequency) over every quasi period touched.

    One rule covers regular periods and short or long stubs.
    """

    def grid(k):
        return add_months(ctx.anchor, k * ctx.months, ctx.eom)

    k = int((start - ctx.anchor).days / (30.4375 * ctx.months))  # estimate, then correct
    while grid(k) > start:
        k -= 1
    while grid(k + 1) <= start:
        k += 1
    total, lo = 0.0, grid(k)
    while lo < end:
        k += 1
        hi = grid(k)
        total += (min(end, hi) - max(start, lo)).days / ((hi - lo).days * ctx.frequency)
        lo = hi
    return total
