"""Property-based adversarial testing with Hypothesis."""

import math
import os
from datetime import date, timedelta

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from bondpx import daycount, pricing
from bondpx.bond import compile_bond
from bondpx.calendars import CONVENTIONS
from bondpx.schema import InputError

# By default the examples are the same on every machine, so the build is
# reproducible. Setting FUZZ_EXAMPLES searches new random ground instead.
_EXAMPLES = int(os.environ.get("FUZZ_EXAMPLES", "0"))
SETTINGS = settings(max_examples=_EXAMPLES or 1500, deadline=None, derandomize=not _EXAMPLES, database=None,
                    suppress_health_check=[HealthCheck.too_slow])


@st.composite
def valuations(draw):
    issue = date(2026, 1, 1) + timedelta(days=draw(st.integers(0, 1500)))
    life = draw(st.integers(1, 20000))
    sheet = {"id": "H", "issue_date": issue.isoformat(), "maturity_date": (issue + timedelta(days=life)).isoformat(),
             "frequency": draw(st.sampled_from([1, 2, 3, 4, 6, 12])), "day_count": draw(st.sampled_from(daycount.NAMES)),
             "record_days": draw(st.integers(0, 25)), "end_of_month": draw(st.booleans()),
             "adjust_accrual": draw(st.booleans()), "business_day_convention": draw(st.sampled_from(CONVENTIONS)),
             "yield_convention": draw(st.sampled_from(["street", "simple_final", "xirr", "continuous"])),
             "coupon": {"type": "fixed", "rate": draw(st.floats(0, 1))}}
    if draw(st.booleans()):
        when = issue + timedelta(days=draw(st.integers(1, life)))
        sheet["calls"] = [{"date": when.isoformat(), "price": draw(st.floats(1, 200))}]
    settle = issue + timedelta(days=draw(st.integers(0, life - 1)))
    kind = draw(st.sampled_from(["yield", "clean_price", "dirty_price"]))
    quote = draw(st.floats(allow_nan=True, allow_infinity=True) if draw(st.booleans())
                 else st.floats(-0.5, 0.5) if kind == "yield" else st.floats(1, 300))
    return sheet, settle, kind, quote


@SETTINGS
@given(valuations())
def test_any_input_is_either_refused_or_priced_consistently(case):
    """Only InputError may escape, and every successful valuation reprices."""
    sheet, settle, kind, quote = case
    try:
        bond = compile_bond(sheet)
        r = pricing.price(bond, None, settle, kind, quote)
    except InputError:
        return
    assert all(map(math.isfinite, r.numbers()))
    assert r.clean_price > 0 and r.modified_duration >= 0 and r.convexity >= 0
    view = bond.view_at(settle)
    dirty = pricing.Basis.of(bond).value(view.flows, r.yield_)[0]
    assert abs(dirty - r.dirty_price) <= 1e-7 * max(1, r.dirty_price)
    assert all(f.interest >= 0 and f.principal >= 0 and f.time >= 0 for f in view.flows)


json_values = st.recursive(
    st.none() | st.booleans() | st.integers() | st.floats() | st.text(max_size=12),
    lambda children: st.lists(children, max_size=4) | st.dictionaries(st.text(max_size=8), children, max_size=4),
    max_leaves=12)
FIELDS = ["id", "issue_date", "maturity_date", "frequency", "day_count", "coupon", "calendar", "redemption",
          "calls", "puts", "amortization", "first_coupon_date", "penultimate_date", "record_days", "settlement_lag",
          "yield_convention", "business_day_convention", "end_of_month", "adjust_accrual", "description"]


@SETTINGS
@given(st.dictionaries(st.sampled_from(FIELDS), json_values, min_size=1, max_size=4))
def test_garbage_fields_never_crash_the_compiler(garbage):
    sheet = {"id": "G", "issue_date": "2026-12-04", "maturity_date": "2031-12-04", "frequency": 2,
             "day_count": "30/360", "coupon": {"type": "fixed", "rate": 0.08}} | garbage
    try:
        compile_bond(sheet)
    except InputError:
        pass
