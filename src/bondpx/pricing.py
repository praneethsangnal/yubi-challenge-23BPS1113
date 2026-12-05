"""Price from yield, yield from price, spread to curve, and risk measures."""

import math
from dataclasses import dataclass, field
from datetime import date

from .bond import Exercise
from .curve import SHIFT
from .schema import InputError

QUOTE_TYPES = ("yield", "clean_price", "dirty_price", "z_spread")
MAX_YIELD = 100.0  # 10,000%
_PRICE_TOL = 1e-13  # relative


class Unattainable(InputError):
    """No yield or spread reproduces the requested price."""


def _ieee_exp(x):
    try:
        return math.exp(x)
    except OverflowError:
        return math.inf


def _discount(loop, *args):
    """Run a discounting loop. math.exp raises where IEEE arithmetic gives
    infinity, and the solver needs that infinity to bracket a root, so the
    rare overflow reruns the loop with a saturating exponential."""
    try:
        return loop(math.exp, *args)
    except OverflowError:
        return loop(_ieee_exp, *args)


def _continuous_sums(exp, flows, y):
    p = d1 = d2 = 0.0
    for time, interest, principal, _, _, _ in flows:
        pv = (interest + principal) * exp(-y * time)
        p += pv
        d1 -= time * pv
        d2 += time * time * pv
    return p, d1, d2


def _compounded_sums(exp, flows, f, lg):
    p = d1 = d2 = 0.0
    step = 1 / f
    for time, interest, principal, _, _, _ in flows:
        pv = (interest + principal) * exp(-(f * time) * lg)
        p += pv
        d1 -= time * pv
        d2 += time * (time + step) * pv
    return p, d1, d2


def _curve_sums(exp, curve, day0, flows, z):
    log_df = curve.log_df_at
    cached = curve.cache.get
    base = log_df(day0)
    v = dv = 0.0
    for _, interest, principal, _, _, day in flows:
        discount = cached(day)
        if discount is None:
            discount = log_df(day)
        t = (day - day0) / 365
        pv = (interest + principal) * exp(discount - base - z * t)
        v += pv
        dv -= t * pv
    return v, dv


@dataclass(frozen=True, slots=True)
class Basis:
    """Compounding rule for one valuation."""

    convention: str = "street"
    frequency: int = 2

    @classmethod
    def of(cls, instrument):
        return cls(instrument.yield_convention, instrument.yield_frequency)

    def is_simple(self, flows):
        return self.convention == "simple_final" and len(flows) == 1

    def lower_bound(self, flows):
        """Yield at which the discount factor diverges."""
        if self.is_simple(flows):
            return -1 / flows[0].time
        return -math.inf if self.convention == "continuous" else -float(self.frequency)

    def value(self, flows, y):
        """Dirty price and its first two derivatives with respect to yield."""
        if self.is_simple(flows):
            t, amount = flows[0].time, flows[0].amount
            g = 1 + y * t
            if g == 0:
                return math.inf, -math.inf, math.inf
            p = amount / g
            d1 = -p * t / g
            return p, d1, -2 * d1 * t / g
        if self.convention == "continuous":
            return _discount(_continuous_sums, flows, y)
        f = self.frequency
        u = y / f
        if u <= -1:
            return math.inf, -math.inf, math.inf
        p, d1, d2 = _discount(_compounded_sums, flows, f, math.log1p(u))
        g = 1 + u
        gg = g * g
        return p, d1 / g, d2 / gg if gg else math.inf

    def solve_yield(self, flows, dirty):
        y = solve(dirty, self.lower_bound(flows), lambda x: self.value(flows, x)[:2])
        # A bracket can collapse onto a singularity for absurd inputs. The test
        # is relative: an absolute one passes a model price of zero for a
        # denormal quote, and risk measures then divide by it.
        if not abs(self.value(flows, y)[0] - dirty) <= 1e-8 * dirty:
            raise Unattainable(f"price {dirty} is not attainable: residual too large at yield {y}")
        return y


def solve(target, bound, value, start=0.05):
    """Find x with value(x)[0] == target for a decreasing function on (bound, inf).

    Newton on log price (nearly linear in yield) kept inside a bracket, with a
    bisection fallback whenever a step would leave it, so it cannot diverge.
    ``value`` returns (price, derivative).
    """
    if not 0 < target < math.inf:
        raise Unattainable(f"dirty price {target} must be positive and finite")
    lo, hi = max(-0.5, bound / 2), 1.0
    tries = 0
    while not value(lo)[0] >= target:
        hi = lo
        lo = 2 * lo - 1 if bound == -math.inf else 0.5 * (lo + bound)
        tries += 1
        if tries > 80:
            raise Unattainable(f"price {target} is not attainable")
    tries = 0
    while not value(hi)[0] <= target:
        lo, hi = hi, 2 * hi + 1
        tries += 1
        if tries > 80:
            raise Unattainable(f"price {target} is not attainable")
    x = start
    if not lo < x < hi:
        x = 0.5 * (lo + hi)
    log_target = math.log(target)
    for _ in range(200):
        v, dv = value(x)
        if abs(v - target) <= _PRICE_TOL * target:
            return x
        if v > target:
            lo = x
        else:
            hi = x
        step = math.nan
        if 0 < v < math.inf and dv < 0:
            step = x - (math.log(v) - log_target) * v / dv
        if not lo < step < hi:
            step = 0.5 * (lo + hi)
        if step == x or hi - lo <= 1e-15 * max(1.0, abs(x)):
            return x
        x = step
    raise Unattainable("solver did not converge")


def curve_value(curve, settle, flows, z):
    """Price at settlement discounting on the curve plus continuous spread z; and d/dz."""
    return _discount(_curve_sums, curve, settle.toordinal(), flows, z)


def solve_spread(curve, settle, flows, dirty, start=0.05):
    z = solve(dirty, -math.inf, lambda x: curve_value(curve, settle, flows, x), start)
    if not abs(curve_value(curve, settle, flows, z)[0] - dirty) <= 1e-8 * dirty:
        raise Unattainable(f"price {dirty} is not attainable with any spread")
    return z


@dataclass(slots=True)
class Result:
    """A full valuation. Prices are per 100 of outstanding principal."""

    id: str
    settlement: date
    clean_price: float = 0.0
    dirty_price: float = 0.0
    accrued_interest: float = 0.0
    ex_interest: bool = False
    outstanding_factor: float = 0.0
    yield_: float = 0.0
    macaulay_duration: float = 0.0
    modified_duration: float = 0.0
    convexity: float = 0.0
    dv01: float = 0.0
    price_yield_elasticity: float = 0.0
    workouts: list = field(default_factory=list)  # (kind, date, yield)
    yield_to_worst: float = 0.0
    worst_date: date = None
    has_curve: bool = False
    curve_dirty_price: float = 0.0  # at zero spread
    z_spread: float = 0.0
    effective_duration: float = 0.0
    effective_convexity: float = 0.0

    def numbers(self):
        """Every float output, in a fixed order (used by the digest and checks)."""
        return (self.clean_price, self.dirty_price, self.accrued_interest, self.yield_, self.macaulay_duration,
                self.modified_duration, self.convexity, self.dv01, self.price_yield_elasticity, self.yield_to_worst,
                self.curve_dirty_price, self.z_spread, self.effective_duration, self.effective_convexity)

    def to_dict(self):
        out = {name: getattr(self, name) for name in self.__slots__ if name not in ("yield_", "workouts")}
        out["yield"] = self.yield_
        out["settlement"] = self.settlement.isoformat()
        out["worst_date"] = self.worst_date.isoformat()
        if self.workouts:
            out["workouts"] = [{"kind": k, "date": d.isoformat(), "yield": y} for k, d, y in self.workouts]
        return out


def price(instrument, curve, settlement, quote_type, quote):
    """Value one bond. The curve may be None for fixed and zero coupon bonds."""
    if quote_type not in QUOTE_TYPES:
        raise InputError(f"quote_type {quote_type!r}: want one of {QUOTE_TYPES}")
    if not isinstance(quote, (int, float)) or not math.isfinite(quote):
        raise InputError("quote must be a finite number")
    if curve is not None and settlement < curve.valuation_date:
        raise InputError(f"settlement {settlement} precedes curve date {curve.valuation_date}")
    view = instrument.view_at(settlement, curve)
    flows, accrued = view.flows, view.accrued
    basis = Basis.of(instrument)
    res = Result(instrument.id, settlement, accrued_interest=accrued, ex_interest=view.ex_interest,
                 outstanding_factor=view.outstanding)
    if quote_type == "yield":
        if abs(quote) > MAX_YIELD:
            raise InputError(f"yield {quote} outside ±{MAX_YIELD} (rates are decimals)")
        if quote <= basis.lower_bound(flows):
            raise InputError(f"yield {quote} is at or below the discounting singularity")
        res.yield_, res.dirty_price = quote, basis.value(flows, quote)[0]
    elif quote_type == "z_spread":
        if curve is None:
            raise InputError("z_spread quote needs a market curve")
        if abs(quote) > 10:
            raise InputError("z_spread outside ±1000%")
        res.dirty_price = curve_value(curve, settlement, flows, quote)[0]
        res.yield_ = basis.solve_yield(flows, res.dirty_price)
    else:
        if not quote > 0:
            raise InputError(f"price {quote} must be positive")
        res.dirty_price = quote + accrued if quote_type == "clean_price" else float(quote)
        res.yield_ = basis.solve_yield(flows, res.dirty_price)
    res.clean_price = res.dirty_price - accrued
    if not (0 < res.clean_price < math.inf and 0 < res.dirty_price < math.inf):
        raise InputError(f"implied clean {res.clean_price} and dirty {res.dirty_price} prices must be positive and finite")

    p, d1, d2 = basis.value(flows, res.yield_)
    res.modified_duration = -d1 / p
    res.convexity = d2 / p
    res.dv01 = -d1 * 1e-4
    res.price_yield_elasticity = -res.modified_duration * res.yield_
    if basis.is_simple(flows):
        res.macaulay_duration = flows[0].time
    elif basis.convention == "continuous":
        res.macaulay_duration = res.modified_duration
    else:
        res.macaulay_duration = res.modified_duration * (1 + res.yield_ / basis.frequency)

    _workouts(instrument, curve, basis, res)
    if curve is not None:
        _curve_measures(instrument, curve, flows, res, quote if quote_type == "z_spread" else None)
    # Last gate: nothing overflowed or undefined leaves the engine.
    if not all(map(math.isfinite, res.numbers())):
        raise InputError("valuation is numerically undefined for these inputs")
    return res


def _workouts(instrument, curve, basis, res):
    res.yield_to_worst, res.worst_date = res.yield_, instrument.maturity
    if not (instrument.calls or instrument.puts):
        return
    res.workouts.append(("maturity", instrument.maturity, res.yield_))
    for kind, options in (("call", instrument.calls), ("put", instrument.puts)):
        for option in options:
            if option.date <= res.settlement:
                continue
            try:
                view = instrument.view_at(res.settlement, curve, Exercise(*option))
            except InputError:
                continue  # entirely inside the record window: not a possible workout
            y = basis.solve_yield(view.flows, res.clean_price + view.accrued)
            res.workouts.append((kind, option.date, y))
            # Only the issuer's calls can make the holder's outcome worse.
            if kind == "call" and y < res.yield_to_worst:
                res.yield_to_worst, res.worst_date = y, option.date


def _bumped(instrument, curve, settle, flows, z, index=None):
    """Prices at constant spread on shifted curves.

    Only floating coupons depend on the curve, so only they are re-projected.
    """
    floating = instrument.coupon.kind == "floating"
    return [curve_value(c, settle, instrument.view_at(settle, c).flows if floating else flows, z)[0]
            for c in curve.shifted(index)]


def _curve_measures(instrument, curve, flows, res, quoted_spread):
    settle = res.settlement
    res.has_curve = True
    res.curve_dirty_price, slope = curve_value(curve, settle, flows, 0.0)
    if quoted_spread is None:
        # One Newton step on log price from zero spread is an excellent start.
        start = 0.05
        if 0 < res.curve_dirty_price < math.inf and slope < 0:
            start = -(math.log(res.curve_dirty_price) - math.log(res.dirty_price)) * res.curve_dirty_price / slope
        res.z_spread = solve_spread(curve, settle, flows, res.dirty_price, start)
    else:
        res.z_spread = float(quoted_spread)
    up, down = _bumped(instrument, curve, settle, flows, res.z_spread)
    # Difference against the model price at z, not the quoted price, so that the
    # solver's residual is not amplified by 1/SHIFT squared.
    mid = curve_value(curve, settle, flows, res.z_spread)[0]
    res.effective_duration = (down - up) / (2 * SHIFT * mid)
    res.effective_convexity = (up + down - 2 * mid) / (SHIFT * SHIFT * mid)


def key_rate_durations(instrument, curve, res):
    """Sensitivity to each market quote in turn, holding z-spread constant."""
    if not res.has_curve:
        raise InputError("key rate durations need a curve valuation")
    flows = instrument.view_at(res.settlement, curve).flows
    out = []
    for i, (tenor, _, _) in enumerate(curve.quotes):
        up, down = _bumped(instrument, curve, res.settlement, flows, res.z_spread, i)
        out.append({"tenor": tenor, "duration": (down - up) / (2 * SHIFT * res.dirty_price)})
    return out
