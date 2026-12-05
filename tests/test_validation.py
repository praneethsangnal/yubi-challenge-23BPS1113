"""Hostile and malformed documents. Python's permissive defaults are the threat."""

import pytest
from helpers import VALUATION, plain

from bondpx import engine
from bondpx.bond import compile_bond
from bondpx.curve import Curve
from bondpx.schema import InputError, loads


@pytest.mark.parametrize("text", [
    '{"a": NaN}', '{"a": Infinity}', '{"a": 1, "a": 2}', "{} {}", "{", "[" * 100000, '{"a": ' + "9" * 5000 + "}",
])
def test_invalid_json_is_rejected(text):
    with pytest.raises(InputError):
        loads(text)


@pytest.mark.parametrize("change", [
    {"surprise": 1}, {"frequency": True}, {"frequency": 2.0}, {"frequency": "2"}, {"frequency": 5},
    {"day_count": "ACT/999"}, {"issue_date": "2026-13-01"}, {"issue_date": "2026-1-1"}, {"issue_date": None},
    {"issue_date": 20261204}, {"maturity_date": "2026-12-04"}, {"end_of_month": 1}, {"redemption": 0},
    {"redemption": 10 ** 400}, {"record_days": -1}, {"coupon": {"type": "fixed", "rate": "0.08"}},
    {"coupon": {"type": "fixed", "rate": -0.01}}, {"coupon": {"type": "fixed", "rat": 0.08}},
    {"coupon": {"type": "floating", "floor": -1}}, {"coupon": {"type": "floating", "floor": 0.05, "cap": 0.01}},
    {"coupon": {"type": "zero", "rate": 0.01}}, {"coupon": {"type": "fixed", "steps": [{"rate": 0.1}]}},
    {"coupon": []}, {"calls": {}}, {"calls": [{"date": "2040-01-01", "price": 100}]},
    {"amortization": [{"date": "2027-07-01", "percent": 10}]},
    {"amortization": [{"date": "2027-06-04", "percent": 100}]}, {"calendar": "NOPE"}, {"id": " "}, {"id": 7},
])
def test_malformed_term_sheets_are_rejected(change):
    with pytest.raises(InputError):
        compile_bond(plain(**change))


@pytest.mark.parametrize("field", ["id", "issue_date", "maturity_date", "frequency", "day_count", "coupon"])
def test_missing_required_fields_are_rejected(field):
    sheet = plain()
    del sheet[field]
    with pytest.raises(InputError):
        compile_bond(sheet)


@pytest.mark.parametrize("market", [
    {"quotes": [{"tenor": "1Y", "type": "par", "rate": 0.06}]},
    {"valuation_date": "2026-12-04", "quotes": []},
    {"valuation_date": "2026-12-04", "quotes": [{"tenor": "Y", "type": "par", "rate": 0.06}]},
    {"valuation_date": "2026-12-04", "quotes": [{"tenor": "7M", "type": "par", "rate": 0.06}]},
    {"valuation_date": "2026-12-04", "quotes": [{"tenor": "1Y", "type": "swap", "rate": 0.06}]},
    {"valuation_date": "2026-12-04", "quotes": [{"tenor": "1Y", "type": "par", "rate": 6}]},
    {"valuation_date": "2026-12-04", "quotes": [{"tenor": "12M", "type": "par", "rate": 0.06},
                                                {"tenor": "1Y", "type": "par", "rate": 0.07}]},
])
def test_malformed_markets_are_rejected(market):
    with pytest.raises(InputError):
        Curve.from_dict(market)


@pytest.mark.parametrize("portfolio", [
    [], {"bonds": []}, {"bonds": [1], "positions": []}, {"bonds": [plain(), plain()], "positions": []},
    {"bonds": [], "positions": [{"bond_id": "T"}]}, {"bonds": [], "positions": [], "calendars": []},
    {"bonds": [], "positions": [{"bond_id": "T", "quote_type": "yield", "quote": True}]},
])
def test_malformed_portfolios_are_rejected(portfolio):
    with pytest.raises(InputError):
        engine.Book(portfolio)


def test_empty_portfolio_prices_to_nothing():
    assert engine.Book({"bonds": [], "positions": []}).price(None, VALUATION, 4).totals["priced"] == 0
