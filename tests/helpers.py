from datetime import date
from pathlib import Path

from bondpx import engine, pricing
from bondpx.bond import compile_bond
from bondpx.curve import Curve
from bondpx.schema import loads

ROOT = Path(__file__).resolve().parent.parent
VALUATION = date(2026, 12, 4)
d = date.fromisoformat


def plain(**changes):
    """A regular semi-annual 30/360 term sheet used as a starting point."""
    sheet = {"id": "T", "issue_date": "2026-12-04", "maturity_date": "2031-12-04", "frequency": 2,
             "day_count": "30/360", "coupon": {"type": "fixed", "rate": 0.08}}
    sheet.update(changes)
    return sheet


def value(sheet, settle, quote_type, quote, curve=None):
    return pricing.price(compile_bond(sheet), curve, d(settle), quote_type, quote)


def read(name):
    return loads((ROOT / "data" / name).read_text())


def sample():
    return engine.Book(read("portfolio.json")), Curve.from_dict(read("market.json"))
