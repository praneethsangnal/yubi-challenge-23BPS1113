"""System invariants on sample and freshly generated data."""

import calendar
import json
import math

import pytest
from helpers import ROOT, VALUATION, d, plain, sample, value

from bondpx import engine, gen, pricing, vector, verify
from bondpx.bond import compile_bond
from bondpx.calendars import month_length
from bondpx.curve import Curve
from bondpx.schema import InputError

def random_curve(seed=99):
    return Curve.from_dict(gen.market(seed, VALUATION))


def test_curve_reprices_its_inputs():
    for seed in range(100):
        summary = verify.curve_checks(random_curve(seed))
        assert not summary.violations, (seed, summary.violations)


def test_par_bond_on_curve_is_worth_par():
    curve = random_curve()
    for tenor, kind, rate in curve.quotes:
        if kind == "par":
            sheet = plain(maturity_date=f"{2026 + int(tenor[:-1])}-12-04", coupon={"type": "fixed", "rate": rate})
            assert value(sheet, "2026-12-04", "z_spread", 0, curve).dirty_price == pytest.approx(100, abs=1e-9)


@pytest.mark.parametrize("day_count", ["ACT/360", "ACT/365F", "30/360", "ACT/ACT-ISDA"])
def test_floater_at_reset_is_par(day_count):
    sheet = plain(day_count=day_count, coupon={"type": "floating"})
    assert value(sheet, "2026-12-04", "z_spread", 0, random_curve()).dirty_price == pytest.approx(100, abs=1e-9)


def test_floater_cap_and_missing_fixing():
    curve = random_curve()
    capped = compile_bond(plain(coupon={"type": "floating", "cap": 0.01, "floor": 0.005}))
    assert capped.view_at(VALUATION, curve).flows[0].interest == pytest.approx(0.5, abs=1e-12)
    seasoned = compile_bond(plain(issue_date="2025-12-04", coupon={"type": "floating"}))
    with pytest.raises(InputError, match="missing fixing"):
        seasoned.view_at(d("2026-02-01"), curve)


def test_key_rates_sum_to_effective_duration():
    book, curve = sample()
    for line in book.price(curve, curve.valuation_date).lines:
        total = math.fsum(k["duration"] for k in
                          pricing.key_rate_durations(book.instrument(line.bond_id), curve, line.result))
        assert total == pytest.approx(line.result.effective_duration, rel=1e-4, abs=1e-4)


def test_effective_convexity_does_not_amplify_solver_residual():
    """A second difference divides by 1e-8, so the base price must be the model's."""
    curve = random_curve()
    sheet = plain(maturity_date="2029-06-04")
    quoted = value(sheet, "2027-01-04", "z_spread", 0.0123456, curve)
    solved = value(sheet, "2027-01-04", "dirty_price", quoted.dirty_price, curve)
    assert solved.effective_convexity == pytest.approx(quoted.effective_convexity, rel=1e-6)


def test_month_lengths_match_the_standard_library():
    for year in range(1896, 2205):
        for month in range(1, 13):
            assert month_length(year, month) == calendar.monthrange(year, month)[1]


def test_callable_yield_to_worst():
    sheet = plain(calls=[{"date": "2028-12-04", "price": 101}, {"date": "2029-03-01", "price": 100.5}],
                  puts=[{"date": "2029-12-04", "price": 100}])
    premium = value(sheet, "2027-01-10", "clean_price", 108)
    assert premium.yield_to_worst < premium.yield_ and len(premium.workouts) == 4
    discount = value(sheet, "2027-01-10", "clean_price", 90)
    assert discount.yield_to_worst == discount.yield_


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_random_portfolios_hold_every_invariant(seed):
    curve = random_curve(seed)
    book = engine.Book(gen.portfolio(seed, 800, VALUATION))
    report = book.price(curve, VALUATION)
    assert report.totals["priced"] >= 792, [l.error for l in report.lines if l.error][:5]
    assert all((line.result is None) == bool(line.error) for line in report.lines)
    assert not any(line.error.startswith("internal error") for line in report.lines)
    summary = verify.batch(book, curve, report)
    assert not summary.violations, summary.violations[:5]


def test_sample_portfolio_matches_independent_reference():
    golden = json.loads((ROOT / "tests" / "testdata" / "golden_sample.json").read_text())
    book, curve = sample()
    report = book.price(curve, curve.valuation_date)
    assert [line.bond_id for line in report.lines] == list(golden["bonds"])
    for line in report.lines:
        got, want = line.result.to_dict(), golden["bonds"][line.bond_id]
        assert got.pop("settlement") == want.pop("settlement")
        for key, expected in want.items():
            assert got[key] == pytest.approx(expected, rel=1e-9, abs=1e-9), (line.bond_id, key)
    for key, expected in golden["totals"].items():
        assert report.totals[key] == pytest.approx(expected, rel=1e-9)


def test_output_is_identical_for_any_worker_count():
    book, curve = sample()
    assert book.price(curve, curve.valuation_date).digest == book.price(curve, curve.valuation_date, 3).digest
    market = gen.market(5, VALUATION)
    document = gen.portfolio(5, 600, VALUATION)
    reference = engine.Book(document).price(Curve.from_dict(market), VALUATION, 1)
    for workers in (2, 3, 8):  # a fresh book each time, so workers compile too
        report = engine.Book(document).price(Curve.from_dict(market), VALUATION, workers)
        assert report.digest == reference.digest and report.totals == reference.totals


def test_bad_instrument_is_isolated():
    positions = [("BAD", "yield", 0.08), ("T", "yield", 0.08), ("MISSING", "yield", 0.08),
                 ("T", "clean_price", -5), ("T", "z_spread", 0.01)]
    book = engine.Book({"bonds": [plain(id="BAD", frequency=5), plain()], "positions": [
        {"bond_id": i, "quote_type": k, "quote": q, "face_held": 1000} for i, k, q in positions]})
    report = book.price(None, VALUATION, 2)
    assert (report.totals["priced"], report.totals["rejected"]) == (1, 4)
    assert report.totals["market_value"] == pytest.approx(1000, abs=1e-9)


@pytest.mark.parametrize("kind,quote", [
    ("yield", math.nan), ("yield", math.inf), ("yield", -2), ("yield", -5), ("yield", 1e300),
    ("clean_price", 0), ("clean_price", -100), ("dirty_price", 1e300), ("clean_price", math.inf),
    ("dirty_price", 5e-324), ("bogus", 1), ("yield", "0.08"),
])
def test_hostile_quotes_are_rejected(kind, quote):
    with pytest.raises(InputError):
        value(plain(), "2027-01-04", kind, quote)


@pytest.mark.parametrize("price", [0.5, 5, 50, 100, 200, 450])
def test_extreme_but_legal_prices_round_trip(price):
    sheet = plain(maturity_date="2076-12-04")
    solved = value(sheet, "2027-01-04", "clean_price", price)
    assert value(sheet, "2027-01-04", "yield", solved.yield_).clean_price == pytest.approx(price, rel=1e-7)


@pytest.mark.parametrize("price", [5e-324, 1e-320, 1e-310])
def test_denormal_prices_do_not_divide_by_zero(price):
    """Found by Hypothesis: the solved yield modelled a price of exactly zero."""
    sheet = plain(maturity_date="2043-12-16", frequency=1, day_count="ACT/360", yield_convention="xirr",
                  coupon={"type": "fixed", "rate": 0.0})
    try:
        r = value(sheet, "2026-12-04", "clean_price", price)
    except InputError:
        return
    assert all(map(math.isfinite, r.numbers())) and r.modified_duration >= 0


def test_negative_yield_prices_above_par():
    assert value(plain(maturity_date="2076-12-04"), "2027-01-04", "yield", -0.01).clean_price > 100


@pytest.mark.parametrize("convention", ["street", "simple_final", "xirr", "continuous"])
def test_yield_conventions_round_trip(convention):
    sheet = plain(yield_convention=convention)
    for settle in ("2027-01-04", "2031-09-15"):
        r = value(sheet, settle, "yield", 0.0912)
        assert value(sheet, settle, "dirty_price", r.dirty_price).yield_ == pytest.approx(0.0912, abs=1e-10)


def test_simple_interest_in_final_period():
    r = value(plain(yield_convention="simple_final"), "2031-09-04", "yield", 0.10)
    assert r.dirty_price == pytest.approx(104 / (1 + 0.10 * 0.25), abs=1e-12)


def test_numpy_kernel_matches_scalar_reference():
    curve = random_curve(4)
    items = []
    for sheet in gen.portfolio(4, 1500, VALUATION)["bonds"]:
        if sheet["coupon"]["type"] == "floating" or sheet.get("yield_convention", "street") not in ("street", "xirr"):
            continue
        book = engine.Book({"calendars": gen.portfolio(4, 1, VALUATION)["calendars"], "bonds": [sheet], "positions": []})
        instrument = book.instrument(sheet["id"])
        items.append((instrument.view_at(VALUATION, curve).flows, pricing.Basis.of(instrument)))
    kernel = vector.FlowBook(items)
    yields = [0.01 + 0.0001 * (i % 1500) for i in range(kernel.size)]
    prices, slopes = kernel.price(yields)
    for (flows, basis), y, p, s in zip(items, yields, prices, slopes):
        scalar = basis.value(flows, y)
        assert p == pytest.approx(scalar[0], rel=1e-12) and s == pytest.approx(scalar[1], rel=1e-12)
    assert kernel.solve_yields(prices) == pytest.approx(yields, abs=1e-9)
    assert math.isnan(vector.FlowBook(items[:1]).solve_yields([-1.0])[0])
