"""Seeded random markets for stress tests and benchmarks. Pricing never uses this."""

import math
import random
from datetime import date, timedelta

from . import daycount
from .calendars import add_months


def market(seed, valuation):
    """A randomly shaped but sane curve snapshot, as a market document."""
    r = random.Random(f"market-{seed}")
    level = 0.055 + 0.02 * r.random()
    slope = -0.005 + 0.018 * r.random()
    tenors = [("1M", 1 / 12), ("3M", .25), ("6M", .5), ("1Y", 1), ("2Y", 2), ("3Y", 3), ("5Y", 5), ("7Y", 7),
              ("10Y", 10), ("15Y", 15), ("20Y", 20), ("30Y", 30)]
    quotes = [{"tenor": t, "type": "deposit" if years < 1 else "par",
               "rate": round(level + slope * (1 - math.exp(-years / 5)) + 0.0004 * (r.random() - 0.5), 6)}
              for t, years in tenors]
    return {"valuation_date": valuation.isoformat(), "par_frequency": 2, "quotes": quotes}


def portfolio(seed, n, valuation):
    """n random bonds with one position each, spanning every supported feature."""
    r = random.Random(f"portfolio-{seed}")
    holidays = sorted({date(y, r.randint(1, 12), r.randint(1, 28)).isoformat()
                       for y in range(valuation.year - 2, valuation.year + 32) for _ in range(10)})
    bonds, positions = [], []
    for i in range(n):
        freq = r.choice([1, 2, 2, 4, 12])
        months = 12 // freq
        years = r.randint(1, 15)
        maturity = add_months(valuation, 12 * years + r.randrange(12)) + timedelta(days=r.randrange(28))
        issue = add_months(valuation, -months * r.randint(1, 6)) - timedelta(days=r.randrange(25 * months))
        eom = r.random() < 0.25
        sheet = {"id": f"SIM-{i:06d}", "issue_date": issue.isoformat(), "maturity_date": maturity.isoformat(),
                 "frequency": freq, "day_count": r.choice(daycount.NAMES), "calendar": "SIM",
                 "business_day_convention": r.choice(["UNADJUSTED", "FOLLOWING", "MODIFIED_FOLLOWING"]),
                 "end_of_month": eom, "settlement_lag": r.randrange(3),
                 "coupon": {"type": "fixed", "rate": round(0.04 + 0.08 * r.random(), 5)}}
        shape = r.randrange(10)
        if shape == 0:
            sheet["coupon"] = {"type": "zero"}
        elif shape == 1:  # every period that began before the valuation date has fixed
            fixings, k = [], 0
            while True:
                d = add_months(maturity, -k * months, eom)
                if d < valuation + timedelta(days=40):
                    fixings.append({"period_start": max(d, issue).isoformat(), "rate": round(0.05 + 0.02 * r.random(), 5)})
                if d <= issue:
                    break
                k += 1
            sheet["coupon"] = {"type": "floating", "spread": round(0.005 + 0.02 * r.random(), 5),
                               "floor": 0.04, "fixings": fixings}
        elif shape == 2:
            sheet["coupon"]["steps"] = [{"from": add_months(valuation, 12).isoformat(),
                                         "rate": round(sheet["coupon"]["rate"] + 0.005, 5)}]
        if sheet["coupon"]["type"] == "fixed":
            if r.random() < 0.25 and years >= 3:
                sheet["amortization"] = [{"date": add_months(maturity, -12 * k, eom).isoformat(), "percent": 25}
                                         for k in (1, 2)]
            if r.random() < 0.25 and years >= 3:
                sheet["calls"] = [{"date": add_months(valuation, 18).isoformat(), "price": 101},
                                  {"date": add_months(valuation, 30).isoformat(), "price": 100}]
            if r.random() < 0.33:
                sheet["record_days"] = r.randint(1, 15)
            if r.random() < 0.1:
                sheet["yield_convention"] = r.choice(["xirr", "continuous", "simple_final"])
        bonds.append(sheet)
        kind = r.choice(["yield", "clean_price", "z_spread"])
        if kind == "clean_price" and sheet["coupon"]["type"] == "zero":
            kind = "yield"
        quote = {"yield": round(0.05 + 0.07 * r.random(), 6), "clean_price": round(90 + 20 * r.random(), 4),
                 "z_spread": round(0.002 + 0.03 * r.random(), 6)}[kind]
        positions.append({"bond_id": sheet["id"], "quote_type": kind, "quote": quote,
                          "face_held": r.randint(1, 500) * 100000})
    return {"calendars": {"SIM": {"holidays": holidays}}, "bonds": bonds, "positions": positions}


def demand(seed, n, elasticity):
    """Observations from a known constant-elasticity market.

    Price responds to the demand shock (so OLS is biased) and to an
    independent supply shock (the instrument).
    """
    r = random.Random(f"demand-{seed}")
    rows = []
    for _ in range(n):
        z = r.gauss(0, 1)
        bench = 0.07 + 0.003 * r.gauss(0, 1)
        u = 0.05 * r.gauss(0, 1)
        log_p = math.log(100) - 0.012 * z - 2.0 * (bench - 0.07) + 0.08 * u + 0.003 * r.gauss(0, 1)
        log_q = math.log(5e8) + elasticity * (log_p - math.log(100)) + 8 * (bench - 0.07) + u
        rows.append((math.exp(log_p), math.exp(log_q), bench, z))
    return rows
