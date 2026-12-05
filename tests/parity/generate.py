"""Generate randomized bonds and price them with QuantLib (independent oracle).

The Go parity test re-prices the same bonds and compares. Regenerate with:
    python3 tests/parity/generate.py --seed 20261205 --count 1500
"""
import argparse
import json
import random

import QuantLib as ql

DAY_COUNTS = ["ACT/360", "ACT/365F", "ACT/ACT-ISDA", "ACT/ACT-ICMA",
              "30/360", "30U/360", "30E/360", "30E/360-ISDA"]
QL_FREQ = {1: ql.Annual, 2: ql.Semiannual, 4: ql.Quarterly, 12: ql.Monthly}


def iso(d):
    return f"{d.year():04d}-{d.month():02d}-{d.dayOfMonth():02d}"


def day_counter(name, schedule, maturity):
    return {
        "ACT/360": lambda: ql.Actual360(),
        "ACT/365F": lambda: ql.Actual365Fixed(),
        "ACT/ACT-ISDA": lambda: ql.ActualActual(ql.ActualActual.ISDA),
        "ACT/ACT-ICMA": lambda: ql.ActualActual(ql.ActualActual.ISMA, schedule),
        "30/360": lambda: ql.Thirty360(ql.Thirty360.BondBasis),
        "30U/360": lambda: ql.Thirty360(ql.Thirty360.USA),
        "30E/360": lambda: ql.Thirty360(ql.Thirty360.European),
        "30E/360-ISDA": lambda: ql.Thirty360(ql.Thirty360.ISDA, maturity),
    }[name]()


def random_date(rng, lo_year, hi_year):
    y, m = rng.randint(lo_year, hi_year), rng.randint(1, 12)
    last = ql.Date.endOfMonth(ql.Date(1, m, y)).dayOfMonth()
    # Over-sample month ends, where day-count rules differ most.
    d = last if rng.random() < 0.25 else rng.randint(1, last)
    return ql.Date(d, m, y)


def build(rng, i):
    freq = rng.choice([1, 2, 2, 4, 12])
    months = 12 // freq
    dc_name = rng.choice(DAY_COUNTS)
    maturity = random_date(rng, 2028, 2055)
    # QuantLib cannot price 30E/360-ISDA bonds maturing at end of February: its
    # redemption leg gets yearFraction(maturity, maturity) = -2/360 and raises.
    # That corner is covered by a hand-computed unit test instead.
    while dc_name == "30E/360-ISDA" and maturity.month() == 2 and ql.Date.isEndOfMonth(maturity):
        maturity = random_date(rng, 2028, 2055)
    eom = rng.random() < 0.5 and ql.Date.isEndOfMonth(maturity)
    periods = rng.randint(2, min(60, 20 * freq))
    grid = lambda k: ql.NullCalendar().advance(maturity, -k * months, ql.Months, ql.Unadjusted, eom)
    stub = rng.choice(["regular", "regular", "short", "long"])
    first = None
    if stub == "regular":
        issue = grid(periods)
    elif stub == "short":
        issue = grid(periods) + rng.randint(2, 25 * months)
        first = grid(periods - 1)
    else:
        issue = grid(periods + 1) + rng.randint(2, 25 * months)
        first = grid(periods - 1)
    args = [issue, maturity, ql.Period(months, ql.Months), ql.NullCalendar(),
            ql.Unadjusted, ql.Unadjusted, ql.DateGeneration.Backward, eom]
    if first is not None:
        args.append(first)
    schedule = ql.Schedule(*args)
    dc = day_counter(dc_name, schedule, maturity)
    coupon = round(rng.uniform(0.0, 0.14), 5)
    redemption = rng.choice([100.0, 100.0, 101.5])
    # A quarter of the cases repay principal early on interior coupon dates.
    dates = list(schedule)
    repayments = []
    if len(dates) > 5 and rng.random() < 0.25:
        cut = sorted(rng.sample(range(2, len(dates) - 1), 2))
        repayments = [{"date": iso(dates[k]), "percent": 25.0} for k in cut]
        notionals = [100.0 - 25.0 * sum(1 for k in cut if k <= i) for i in range(len(dates) - 1)]
        redemption = 100.0
        bond = ql.AmortizingFixedRateBond(0, notionals, schedule, [coupon], dc, ql.Unadjusted, issue)
    else:
        bond = ql.FixedRateBond(0, 100.0, schedule, [coupon], dc, ql.Unadjusted, redemption, issue)

    span = maturity - issue
    settle = issue + rng.randint(0, max(span - 40, 0))
    ql.Settings.instance().evaluationDate = settle
    y = round(rng.uniform(-0.005, 0.18), 6)
    rate = ql.InterestRate(y, dc, ql.Compounded, QL_FREQ[freq])
    clean = ql.BondFunctions.cleanPrice(bond, rate, settle)

    sheet = {
        "id": f"QL-{i:05d}", "issue_date": iso(issue), "maturity_date": iso(maturity),
        "frequency": freq, "day_count": dc_name, "end_of_month": eom,
        "coupon": {"type": "fixed", "rate": coupon}, "redemption": redemption,
    }
    if first is not None:
        sheet["first_coupon_date"] = iso(first)
    if repayments:
        sheet["amortization"] = repayments
    # Known, intentional difference. QuantLib builds notional ICMA periods for a
    # front stub by stepping back one period at a time from the first coupon, so
    # once a step is clipped to a short month the day is lost (30 Jun steps to
    # 30 Dec although the bond pays on the 31st). bondpx always offsets from the
    # maturity anchor. Such cases are flagged, counted and not compared.
    clipped = False
    if dc_name == "ACT/ACT-ICMA" and first is not None:
        stepped, k = first, periods - 1
        while stepped > issue:
            k += 1
            stepped = ql.NullCalendar().advance(stepped, -months, ql.Months, ql.Unadjusted, eom)
            if stepped != grid(k):
                clipped = True
                break
    return {
        "clipped_stub": clipped,
        "sheet": sheet, "settlement": iso(settle), "yield": y, "stub": stub,
        "dates": [iso(d) for d in schedule],
        "accrued": bond.accruedAmount(settle),
        "clean": clean,
        "modified": ql.BondFunctions.duration(bond, rate, ql.Duration.Modified, settle),
        "convexity": ql.BondFunctions.convexity(bond, rate, settle),
    }


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--seed", type=int, default=20261205)
    p.add_argument("--count", type=int, default=1500)
    p.add_argument("--out", default="tests/testdata/quantlib_parity.json")
    a = p.parse_args()
    rng = random.Random(a.seed)
    cases = [build(rng, i) for i in range(a.count)]
    with open(a.out, "w") as f:
        json.dump({"quantlib": ql.__version__, "seed": a.seed, "cases": cases}, f, separators=(",", ":"))
        f.write("\n")
    print(f"wrote {len(cases)} cases to {a.out}")


if __name__ == "__main__":
    main()
