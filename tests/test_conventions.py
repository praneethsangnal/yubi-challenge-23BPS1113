"""Reference values and schedule conventions."""

import pytest
from helpers import d, plain, value

from bondpx import daycount
from bondpx.bond import compile_bond
from bondpx.calendars import Calendar
from bondpx.schema import InputError


def icma(anchor, months, frequency):
    return daycount.Context(d(anchor), months, frequency)


# Worked examples from the ISDA market-conventions paper and ISDA 2006.
@pytest.mark.parametrize("convention,start,end,context,expected", [
    ("ACT/ACT-ISDA", "2003-11-01", "2004-05-01", daycount.Context(), 0.497724380567),
    ("ACT/ACT-ICMA", "2003-11-01", "2004-05-01", icma("2004-05-01", 6, 2), 0.5),
    ("ACT/ACT-ISDA", "1999-02-01", "1999-07-01", daycount.Context(), 0.410958904110),
    ("ACT/ACT-ICMA", "1999-02-01", "1999-07-01", icma("1999-07-01", 12, 1), 0.410958904110),
    ("ACT/ACT-ISDA", "2002-08-15", "2003-07-15", daycount.Context(), 0.915068493151),
    ("ACT/ACT-ICMA", "2002-08-15", "2003-07-15", icma("2003-07-15", 6, 2), 0.915760869565),
    ("ACT/360", "2026-01-01", "2026-07-01", daycount.Context(), 181 / 360),
    ("ACT/365F", "2028-01-01", "2029-01-01", daycount.Context(), 366 / 365),
    ("30/360", "2026-01-31", "2026-03-31", daycount.Context(), 60 / 360),
    ("30/360", "2026-02-28", "2026-03-31", daycount.Context(), 33 / 360),
    ("30U/360", "2026-02-28", "2026-03-31", daycount.Context(), 30 / 360),
    ("30U/360", "2027-02-28", "2028-02-29", daycount.Context(), 1.0),
    ("30E/360", "2026-02-28", "2026-03-31", daycount.Context(), 32 / 360),
    ("30E/360-ISDA", "2007-08-31", "2008-02-29", daycount.Context(maturity=d("2010-02-28")), 0.5),
    ("30E/360-ISDA", "2007-08-31", "2008-02-29", daycount.Context(maturity=d("2008-02-29")), 179 / 360),
])
def test_day_count_reference_values(convention, start, end, context, expected):
    assert daycount.fraction(convention, d(start), d(end), context) == pytest.approx(expected, abs=1e-12)


def test_spreadsheet_reference_values():
    """Microsoft's documented PRICE and YIELD examples (US 30/360, semi-annual)."""
    sheet = plain(issue_date="2007-11-15", maturity_date="2017-11-15", day_count="30U/360",
                  coupon={"type": "fixed", "rate": 0.0575})
    assert value(sheet, "2008-02-15", "yield", 0.065).clean_price == pytest.approx(94.63436162, abs=5e-9)
    sheet["maturity_date"] = "2016-11-15"
    assert value(sheet, "2008-02-15", "clean_price", 95.04287).yield_ == pytest.approx(0.065, abs=1e-7)


def test_month_end_schedule_does_not_drift():
    bond = compile_bond(plain(issue_date="2026-08-31", maturity_date="2028-08-31"))
    assert [p.end for p in bond.periods] == [d(x) for x in ("2027-02-28", "2027-08-31", "2028-02-29", "2028-08-31")]


def test_stubs():
    sheet = plain(issue_date="2026-03-10", maturity_date="2029-06-15")
    short = compile_bond(sheet)
    assert short.periods[0].end == d("2026-06-15")
    long = compile_bond(sheet | {"first_coupon_date": "2026-12-15"})
    assert long.periods[0].end == d("2026-12-15") and len(long.periods) == len(short.periods) - 1
    back = compile_bond(sheet | {"penultimate_date": "2029-03-15"}).periods[-1]
    assert (back.start, back.end) == (d("2029-03-15"), d("2029-06-15"))
    with pytest.raises(InputError, match="not on the coupon grid"):
        compile_bond(sheet | {"first_coupon_date": "2026-11-01"})


def test_clipped_stub_stays_on_coupon_cycle():
    """The one deliberate departure from QuantLib: 31 Oct to 30 Nov, not 30 Oct."""
    bond = compile_bond(plain(issue_date="2040-11-05", first_coupon_date="2040-11-30", maturity_date="2041-05-31",
                              frequency=12, day_count="ACT/ACT-ICMA"))
    assert bond.periods[0].fraction == pytest.approx(25 / (30 * 12), abs=1e-15)


@pytest.mark.parametrize("convention,expected", [
    ("UNADJUSTED", "2027-01-31"), ("FOLLOWING", "2027-02-01"), ("MODIFIED_FOLLOWING", "2027-01-28"),
    ("PRECEDING", "2027-01-28"), ("MODIFIED_PRECEDING", "2027-01-28"),
])
def test_business_day_rolls(convention, expected):
    calendar = Calendar(holidays=[d("2027-01-29")])
    assert calendar.adjust(d("2027-01-31"), convention) == d(expected)
    assert calendar.adjust(d("2027-05-01"), "MODIFIED_PRECEDING") == d("2027-05-03")


def test_amortisation_returns_exactly_the_face():
    bond = compile_bond(plain(amortization=[{"date": "2029-12-04", "percent": 30}, {"date": "2030-12-04", "percent": 30}]))
    assert sum(p.repaid for p in bond.periods) == pytest.approx(1, abs=1e-15)
    view = bond.view_at(d("2030-01-15"))
    assert view.outstanding == pytest.approx(0.7, abs=1e-15)
    assert sum(f.principal for f in view.flows) == pytest.approx(100, abs=1e-12)


def test_ex_interest_window():
    sheet = plain(record_days=15)
    cum, ex = value(sheet, "2027-05-20", "yield", 0.09), value(sheet, "2027-05-21", "yield", 0.09)
    assert not cum.ex_interest and ex.ex_interest
    assert ex.accrued_interest == pytest.approx(-4 * 13 / 180, abs=1e-12)
    assert ex.clean_price == pytest.approx(cum.clean_price, abs=0.02)
    assert 3.9 < cum.dirty_price - ex.dirty_price < 4


def test_ex_interest_on_amortising_repayment():
    """The buyer forgoes interest only on the principal actually bought."""
    sheet = plain(record_days=15, amortization=[{"date": "2027-06-04", "percent": 50}])
    r = value(sheet, "2027-05-24", "yield", 0.08)
    assert r.outstanding_factor == pytest.approx(0.5, abs=1e-15)
    assert r.accrued_interest == pytest.approx(-100 * 0.08 * 10 / 360, abs=1e-12)
    assert r.clean_price == pytest.approx(100, abs=0.02)


def test_coupon_date_and_settlement_boundaries():
    assert value(plain(), "2027-06-04", "yield", 0.08).accrued_interest == 0
    assert value(plain(), "2026-12-04", "yield", 0.08).clean_price == pytest.approx(100, abs=1e-12)
    for settle in ("2026-12-03", "2031-12-04", "2040-01-01"):
        with pytest.raises(InputError):
            compile_bond(plain()).view_at(d(settle))
