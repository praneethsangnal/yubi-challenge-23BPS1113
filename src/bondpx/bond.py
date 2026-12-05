"""Compile a declarative term sheet into a schedule and a buyer's cash flows."""

from dataclasses import dataclass
from datetime import date, timedelta
from typing import NamedTuple

from . import daycount
from .calendars import CONVENTIONS, WEEKENDS_ONLY, add_months
from .schema import InputError, array, boolean, integer, number, obj, optional_date, parse_date, string

YIELD_CONVENTIONS = ("street", "simple_final", "xirr", "continuous")
FREQUENCIES = (1, 2, 3, 4, 6, 12)
MAX_RATE = 10.0

_REQUIRED = ("id", "issue_date", "maturity_date", "frequency", "day_count", "coupon")
_OPTIONAL = ("description", "first_coupon_date", "penultimate_date", "business_day_convention", "calendar",
             "adjust_accrual", "end_of_month", "redemption", "amortization", "calls", "puts", "record_days",
             "settlement_lag", "yield_convention")


class Period(NamedTuple):
    start: date  # accrual start
    end: date  # accrual end
    pay: date  # business-day adjusted payment date
    record: date  # settlement after this date forfeits the payment
    rate: float  # fixed rate; unused for floating periods
    fraction: float  # day-count fraction of the whole period
    outstanding: float  # fraction of original face during the period
    repaid: float  # fraction of original face repaid at the end


class Flow(NamedTuple):
    """One cash flow to a buyer, per 100 of principal outstanding at settlement."""

    time: float  # yield-convention time in years
    interest: float
    principal: float
    end: date  # accrual end
    pay: date
    day: int  # pay date as a proleptic ordinal, for curve discounting

    @property
    def amount(self):
        return self.interest + self.principal


class View(NamedTuple):
    flows: list
    accrued: float  # negative inside an ex-interest window
    outstanding: float
    ex_interest: bool


class Exercise(NamedTuple):
    date: date
    price: float  # per 100 of outstanding principal


@dataclass(frozen=True, slots=True)
class Coupon:
    kind: str
    rate: float = 0.0
    steps: tuple = ()  # (from date, rate), sorted
    spread: float = 0.0
    floor: float = 0.0
    cap: float | None = None
    fixings: dict = None  # period start -> index rate


@dataclass(frozen=True, slots=True)
class Instrument:
    """A validated, compiled bond. Immutable and safe to share."""

    id: str
    issue: date
    maturity: date
    frequency: int
    day_count: str
    calendar: object
    roll: str
    coupon: Coupon
    redemption: float
    calls: tuple
    puts: tuple
    record_days: int
    settlement_lag: int
    yield_convention: str
    context: daycount.Context
    periods: tuple

    @property
    def yield_frequency(self):
        return 1 if self.yield_convention == "xirr" else self.frequency

    def settlement_date(self, trade):
        return self.calendar.add_business_days(self.calendar.adjust(trade, "FOLLOWING"), self.settlement_lag)

    def _rate(self, period, projector):
        c = self.coupon
        if c.kind != "floating":
            return period.rate
        index = c.fixings.get(period.start)
        if index is None:
            if projector is None:
                raise InputError("floating bond needs a market curve")
            if period.start < projector.valuation_date:
                raise InputError(f"missing fixing for period starting {period.start}")
            index = projector.forward(period.start, period.end, period.fraction)
        rate = max(index + c.spread, c.floor)
        return rate if c.cap is None else min(rate, c.cap)

    def view_at(self, settle, projector=None, exercise=None):
        """Flows, accrued and outstanding for a buyer settling on ``settle``.

        With ``exercise``, the schedule is cut short by redemption on that date.
        """
        if not self.issue <= settle < self.maturity:
            raise InputError(f"settlement {settle} outside [{self.issue}, {self.maturity})")
        if exercise is not None and exercise.date <= settle:
            raise InputError(f"exercise date {exercise.date} is not after settlement")
        periods = self.periods
        first = 0
        while first < len(periods) and periods[first].end <= settle:
            first += 1
        if first == len(periods):
            raise InputError(f"no cash flows after {settle}")
        bought = periods[first].outstanding
        per100 = 100 / bought
        xirr = self.yield_convention == "xirr"
        floating = self.coupon.kind == "floating"
        flows, accrued, ex_interest, remaining, t = [], 0.0, False, bought, 0.0
        for i in range(first, len(periods)):
            p = periods[i]
            rate = self._rate(p, projector) if floating else p.rate
            end, pay, frac, repaid, last = p.end, p.pay, p.fraction, p.repaid, False
            if i == len(periods) - 1:
                repaid = p.repaid * self.redemption / 100
            if exercise is not None and exercise.date <= p.end:
                if exercise.date < p.end:
                    end, pay = exercise.date, self.calendar.adjust(exercise.date, self.roll)
                    frac = daycount.fraction(self.day_count, p.start, exercise.date, self.context)
                repaid, last = p.outstanding * exercise.price / 100, True
            interest = rate * frac * p.outstanding * per100
            elapsed = 0.0
            if i == first and settle > p.start:
                elapsed = daycount.fraction(self.day_count, p.start, settle, self.context)
                t = frac - elapsed
            else:
                t += frac
            skip = False
            if i == first:
                if self.record_days > 0 and settle > p.record and settle > p.start:
                    # The seller keeps the whole payment and compensates the
                    # buyer through negative accrued on the principal bought.
                    skip = ex_interest = True
                    accrued = -rate * (frac - elapsed) * 100
                    remaining -= p.repaid
                else:
                    accrued = rate * elapsed * 100
            if not skip:
                time = (pay - settle).days / 365 if xirr else t
                principal = repaid * per100
                if interest + principal > 0:
                    flows.append(Flow(time, interest, principal, end, pay, pay.toordinal()))
            if last:
                break
        if ex_interest:
            # Re-base to the principal the buyer is actually entitled to.
            if remaining <= 0 or not flows:
                raise InputError(f"settlement {settle} is inside the final record window")
            scale = bought / remaining
            flows = [f._replace(interest=f.interest * scale, principal=f.principal * scale) for f in flows]
            bought = remaining
        if not flows:
            raise InputError(f"no positive cash flows after {settle}")
        for f in flows:
            # 30/360 can give zero time to a one-day final period (30th to 31st).
            if f.time < 0 or (f.time == 0 and self.yield_convention == "simple_final"):
                raise InputError(f"non-positive discount time for flow on {f.pay}")
        return View(flows, accrued, bought, ex_interest)


def compile_bond(doc, calendars=None):
    """Validate a term-sheet dictionary and generate its schedule."""
    ident = doc.get("id") if isinstance(doc, dict) else None
    try:
        return _compile(doc, calendars or {})
    except InputError as exc:
        raise InputError(f"bond {ident!r}: {exc}") from None
    except (OverflowError, ValueError) as exc:  # date arithmetic at the limits
        raise InputError(f"bond {ident!r}: {exc}") from None


def _coupon(doc):
    obj(doc, "coupon", ("type",), ("rate", "steps", "spread", "floor", "cap", "fixings"))
    kind = doc["type"]
    rate = number(doc.get("rate", 0), "coupon.rate", -MAX_RATE, MAX_RATE)
    steps = []
    for s in array(doc.get("steps"), "coupon.steps", 500):
        obj(s, "coupon.steps", ("from", "rate"))
        steps.append((parse_date(s["from"], "steps.from"), number(s["rate"], "steps.rate", 0, MAX_RATE)))
    if kind == "fixed":
        if rate < 0:
            raise InputError("fixed coupon rate must be non-negative")
        return Coupon(kind, rate, tuple(sorted(steps)))
    if kind == "zero":
        if rate or steps:
            raise InputError("zero coupon bond cannot carry a rate")
        return Coupon(kind)
    if kind != "floating":
        raise InputError(f"coupon type {kind!r}: want fixed, floating or zero")
    # A negative coupon would break price monotonicity in yield, so floor >= 0.
    floor = doc.get("floor")
    floor = 0.0 if floor is None else number(floor, "coupon.floor", 0, MAX_RATE)
    cap = doc.get("cap")
    cap = None if cap is None else number(cap, "coupon.cap", floor, MAX_RATE)
    fixings = {}
    for f in array(doc.get("fixings"), "coupon.fixings", 2000):
        obj(f, "coupon.fixings", ("period_start", "rate"))
        fixings[parse_date(f["period_start"], "fixings.period_start")] = number(f["rate"], "fixings.rate", -MAX_RATE, MAX_RATE)
    return Coupon(kind, spread=number(doc.get("spread", 0), "coupon.spread", -MAX_RATE, MAX_RATE),
                  floor=floor, cap=cap, fixings=fixings)


def _unadjusted_dates(issue, maturity, first, penultimate, months, eom, zero):
    """Accrual boundaries from issue to maturity, and the regular grid anchor.

    Dates are generated as anchor - k*months, never stepped from the previous
    date, so month-end clipping cannot drift (31 Aug, 28 Feb, 31 Aug).
    """
    if zero:
        return [issue, maturity], maturity
    anchor = maturity
    if penultimate is not None:
        if not issue < penultimate < maturity:
            raise InputError("penultimate_date must lie inside (issue, maturity)")
        anchor = penultimate
    floor = issue
    if first is not None:
        if not issue < first <= anchor:
            raise InputError("first_coupon_date must lie inside (issue, maturity]")
        floor = first
    reverse = [maturity] if anchor != maturity else []
    k = 0
    while (d := add_months(anchor, -k * months, eom)) > floor:
        reverse.append(d)
        k += 1
    if first is not None:
        if d != first:
            raise InputError(f"first_coupon_date {first} is not on the coupon grid")
        reverse.append(first)
    reverse.append(issue)
    return reverse[::-1], anchor


def _compile(doc, calendars):
    obj(doc, "term sheet", _REQUIRED, _OPTIONAL)
    ident = string(doc["id"], "id")
    if not ident.strip() or len(ident) > 200:
        raise InputError("id must be 1 to 200 characters")
    issue = parse_date(doc["issue_date"], "issue_date")
    maturity = parse_date(doc["maturity_date"], "maturity_date")
    if maturity <= issue:
        raise InputError("maturity_date must be after issue_date")
    frequency = integer(doc["frequency"], "frequency", 1, 12)
    if frequency not in FREQUENCIES:
        raise InputError(f"frequency {frequency}: want one of {FREQUENCIES}")
    day_count = string(doc["day_count"], "day_count").upper()
    if day_count not in daycount.NAMES:
        raise InputError(f"unknown day_count {day_count!r}")
    roll = string(doc.get("business_day_convention") or "UNADJUSTED", "business_day_convention").upper()
    if roll not in CONVENTIONS:
        raise InputError(f"unknown business_day_convention {roll!r}")
    calendar = WEEKENDS_ONLY
    if name := doc.get("calendar"):
        if string(name, "calendar") not in calendars:
            raise InputError(f"calendar {name!r} not supplied")
        calendar = calendars[name]
    yield_convention = string(doc.get("yield_convention") or "street", "yield_convention").lower()
    if yield_convention not in YIELD_CONVENTIONS:
        raise InputError(f"unknown yield_convention {yield_convention!r}")
    redemption = number(doc.get("redemption", 100), "redemption", 1e-6, 1000)
    record_days = integer(doc.get("record_days", 0), "record_days", 0, 25)
    lag = integer(doc.get("settlement_lag", 0), "settlement_lag", 0, 30)
    eom = boolean(doc.get("end_of_month", False), "end_of_month")
    adjust_accrual = boolean(doc.get("adjust_accrual", False), "adjust_accrual")
    string(doc.get("description", ""), "description")
    coupon = _coupon(doc["coupon"])

    months = 12 // frequency
    dates, anchor = _unadjusted_dates(issue, maturity, optional_date(doc, "first_coupon_date", "term sheet"),
                                      optional_date(doc, "penultimate_date", "term sheet"), months, eom,
                                      coupon.kind == "zero")
    context = daycount.Context(anchor, months, frequency, eom, maturity)

    repay = {}
    for a in array(doc.get("amortization"), "amortization", 500):
        obj(a, "amortization", ("date", "percent"))
        when = parse_date(a["date"], "amortization.date")
        percent = number(a["percent"], "amortization.percent", 1e-9, 100)
        repay[when] = repay.get(when, 0.0) + percent / 100
    interior = set(dates[1:-1])
    if bad := [d for d in repay if d not in interior]:
        raise InputError(f"amortization date {bad[0]} must be an unadjusted coupon date before maturity")
    if sum(repay.values()) >= 1 - 1e-11:
        raise InputError("amortization must leave principal to repay at maturity")

    accrual = list(dates)
    if adjust_accrual:  # issue and maturity stay as contracted
        accrual[1:-1] = [calendar.adjust(d, roll) for d in dates[1:-1]]
    periods, outstanding = [], 1.0
    for i in range(1, len(dates)):
        start, end = accrual[i - 1], accrual[i]
        if end <= start:
            raise InputError(f"empty accrual period ending {end}")
        pay = calendar.adjust(dates[i], roll)
        rate = coupon.rate
        for since, stepped in coupon.steps:
            if since <= dates[i - 1]:
                rate = stepped
        repaid = outstanding if i == len(dates) - 1 else repay.get(dates[i], 0.0)
        periods.append(Period(start, end, pay, pay - timedelta(days=record_days), rate,
                              daycount.fraction(day_count, start, end, context), outstanding, repaid))
        outstanding -= repaid
        if abs(outstanding) < 1e-12:
            outstanding = 0.0

    options = []
    for key in ("calls", "puts"):
        parsed = []
        for e in array(doc.get(key), key, 500):
            obj(e, key, ("date", "price"))
            when = parse_date(e["date"], f"{key}.date")
            if not issue < when <= maturity:
                raise InputError(f"exercise date {when} outside bond life")
            parsed.append(Exercise(when, number(e["price"], f"{key}.price", 1e-6, 1000)))
        options.append(tuple(parsed))

    return Instrument(ident, issue, maturity, frequency, day_count, calendar, roll, coupon, redemption,
                      options[0], options[1], record_days, lag, yield_convention, context, tuple(periods))
