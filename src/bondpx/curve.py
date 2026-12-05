"""Discount curve bootstrapped from market quotes.

Log-linear in discount factor, which means piecewise-flat forward rates.
"""

import math
from bisect import bisect_left
from datetime import date

from .calendars import add_months
from .schema import InputError, array, integer, number, obj, parse_date, string

SHIFT = 1e-4  # quote bump for effective and key-rate risk


def _tenor_months(tenor):
    s = tenor.upper()
    count, unit = s[:-1], s[-1:]
    if count.isascii() and count.isdigit() and len(count) <= 4 and int(count) > 0:
        n = int(count)
        if unit == "Y" and n <= 100:
            return 12 * n
        if unit == "M" and n <= 1200:
            return n
    raise InputError(f"tenor {tenor!r}: want months or years up to 100Y, e.g. 6M or 5Y")


class Curve:
    """Immutable apart from a memo of shifted curves."""

    def __init__(self, valuation_date, quotes, par_frequency=2):
        """quotes is a list of (tenor, type, rate); type is 'deposit' or 'par'."""
        if par_frequency not in (1, 2, 4, 12):
            raise InputError("market: par_frequency must be 1, 2, 4 or 12")
        if not 1 <= len(quotes) <= 200:
            raise InputError("market: want between 1 and 200 quotes")
        self.valuation_date = valuation_date
        self.par_frequency = par_frequency
        self.quotes = sorted(quotes, key=lambda q: _tenor_months(q[0]))
        self._base = valuation_date.toordinal()
        self._days = [self._base]
        self._log_df = [0.0]
        self.cache = {}  # date ordinal -> log discount factor; read directly by pricing
        self._shifts = {}
        for tenor, kind, rate in self.quotes:
            months = _tenor_months(tenor)
            maturity = add_months(valuation_date, months)
            if maturity.toordinal() <= self._days[-1]:
                raise InputError(f"quote {tenor}: duplicate maturity")
            if not -1 <= rate <= 1:
                raise InputError(f"quote {tenor}: rate {rate} outside ±100%")
            self._days.append(maturity.toordinal())
            self._log_df.append(0.0)
            if kind == "deposit":
                growth = 1 + rate * (self._days[-1] - self._base) / 365
                if growth <= 0:
                    raise InputError(f"quote {tenor}: implies a non-positive discount factor")
                self._log_df[-1] = -math.log(growth)
            elif kind == "par":
                step = 12 // par_frequency
                if months % step:
                    raise InputError(f"quote {tenor}: not a whole number of coupon periods")
                self._solve_par(tenor, rate, months // step, step)
            else:
                raise InputError(f"quote {tenor}: type {kind!r}, want deposit or par")
        self.cache.clear()

    @classmethod
    def from_dict(cls, doc):
        obj(doc, "market", ("valuation_date", "quotes"), ("par_frequency",))
        quotes = []
        for q in array(doc["quotes"], "market.quotes", 200):
            obj(q, "quote", ("tenor", "type", "rate"))
            quotes.append((string(q["tenor"], "tenor"), string(q["type"], "type"), number(q["rate"], "rate", -1, 1)))
        return cls(parse_date(doc["valuation_date"], "valuation_date"), quotes,
                   integer(doc.get("par_frequency", 2), "par_frequency", 1, 12))

    def _par_dates(self, periods, step):
        return [add_months(self.valuation_date, k * step).toordinal() for k in range(1, periods + 1)]

    def _par_value(self, coupon, coupon_days, upto):
        """Value of a par instrument using only nodes [0, upto]."""
        value = 0.0
        for day in coupon_days:
            value += coupon * math.exp(self._interpolate(day, upto))
        return value + math.exp(self._log_df[upto])

    def _solve_par(self, tenor, rate, periods, step):
        """Bisection for the newest node: par value increases with its log DF."""
        last = len(self._log_df) - 1
        coupon = rate / self.par_frequency
        coupon_days = self._par_dates(periods, step)
        # Coupons before the previous node do not depend on the unknown.
        known = [d for d in coupon_days if d <= self._days[last - 1]]
        fixed = sum(coupon * math.exp(self._interpolate(d, last - 1)) for d in known)
        open_days = coupon_days[len(known):]

        def error(x):
            self._log_df[last] = x
            return fixed + self._par_value(coupon, open_days, last) - 1

        lo, hi = -60.0, 10.0
        if error(lo) > 0 or error(hi) < 0:
            raise InputError(f"quote {tenor}: cannot bracket a discount factor")
        for _ in range(200):
            mid = 0.5 * (lo + hi)
            if not lo < mid < hi:
                break
            if error(mid) > 0:
                hi = mid
            else:
                lo = mid
        self._log_df[last] = 0.5 * (lo + hi)

    def _interpolate(self, day, upto):
        if day <= self._base:
            return 0.0
        days, logs = self._days, self._log_df
        i = min(bisect_left(days, day, 0, upto + 1), upto)  # beyond the end: flat forward
        if days[i] == day:
            return logs[i]
        a, b = days[i - 1], days[i]
        return logs[i - 1] + (day - a) / (b - a) * (logs[i] - logs[i - 1])

    def log_df_at(self, day):
        """Log discount factor at a date ordinal, memoised."""
        out = self.cache.get(day)
        if out is None:
            out = self.cache[day] = self._interpolate(day, len(self._days) - 1)
        return out

    def log_df(self, d):
        return self.log_df_at(d.toordinal())

    def df(self, d):
        return math.exp(self.log_df(d))

    def zero_rate(self, d):
        days = max(d.toordinal() - self._base, 1)
        return -self.log_df_at(self._base + days) * 365 / days

    def forward(self, start, end, year_fraction):
        """Simple forward rate for a period of the given day-count fraction."""
        if year_fraction <= 0:
            raise InputError(f"forward {start}..{end}: non-positive accrual")
        try:
            return math.expm1(self.log_df(start) - self.log_df(end)) / year_fraction
        except OverflowError:
            raise InputError(f"forward {start}..{end}: not representable") from None

    def shifted(self, index=None):
        """(up, down) curves with one quote (or all) moved by SHIFT, built once."""
        pair = self._shifts.get(index)
        if pair is None:
            pair = self._shifts[index] = tuple(
                Curve(self.valuation_date,
                      [(t, k, r + delta if index is None or i == index else r) for i, (t, k, r) in enumerate(self.quotes)],
                      self.par_frequency)
                for delta in (SHIFT, -SHIFT))
        return pair

    def points(self):
        out = []
        for i, (tenor, _, rate) in enumerate(self.quotes, start=1):
            d = date.fromordinal(self._days[i])
            out.append({"tenor": tenor, "date": d.isoformat(), "quote": rate,
                        "discount_factor": math.exp(self._log_df[i]), "zero_rate": self.zero_rate(d)})
        return out

    def repricing_errors(self):
        out = []
        for i, (tenor, kind, rate) in enumerate(self.quotes, start=1):
            if kind == "deposit":
                out.append(math.exp(self._log_df[i]) * (1 + rate * (self._days[i] - self._base) / 365) - 1)
            else:
                step = 12 // self.par_frequency
                days = self._par_dates(_tenor_months(tenor) // step, step)
                out.append(self._par_value(rate / self.par_frequency, days, i) - 1)
        return out
