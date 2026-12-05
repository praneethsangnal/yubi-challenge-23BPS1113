"""Statistical calibration against a known truth."""

import pytest

from bondpx import elasticity, gen
from bondpx.schema import InputError


def test_two_stage_least_squares_calibration():
    truth, reps = -8.0, 1000
    iv = ols = covered = 0
    for seed in range(reps):
        model = elasticity.fit(gen.demand(seed, 400, truth))
        iv += model.iv.elasticity
        ols += model.ols.elasticity
        lo, hi = model.iv.interval
        covered += lo <= truth <= hi
    print(f"truth {truth} | mean 2SLS {iv / reps:.4f} | mean OLS {ols / reps:.4f} | coverage {covered / reps:.3f}")
    assert iv / reps == pytest.approx(truth, abs=0.05)
    assert abs(ols / reps - truth) > 0.5  # simultaneity bias is visible
    assert 0.93 <= covered / reps <= 0.97


def test_clearing_price_inverts_demand():
    model = elasticity.fit(gen.demand(11, 2000, -6))
    c = model.clearing_price(6e8, 0.07)
    assert model.demand(c["clearing_price"], 0.07) == pytest.approx(6e8, rel=1e-12)
    assert c["ci95_low"] < c["clearing_price"] < c["ci95_high"]


def test_refuses_when_evidence_is_missing():
    with pytest.raises(InputError, match="includes zero"):
        elasticity.fit(gen.demand(3, 2000, 4)).clearing_price(6e8, 0.07)
    unrelated = [(p, q, b, other[3]) for (p, q, b, _), other in
                 zip(gen.demand(4, 500, -8), gen.demand(5, 500, -8))]
    weak = elasticity.fit(unrelated)
    assert weak.weak_instrument
    with pytest.raises(InputError, match="too weak"):
        weak.clearing_price(6e8, 0.07)


@pytest.mark.parametrize("rows", [
    gen.demand(1, 5, -8),
    [(p, q, 0.07, z) for p, q, _, z in gen.demand(1, 100, -8)],
    [(p, -q, b, z) for p, q, b, z in gen.demand(1, 100, -8)],
    [(100.0, 1e8, 0.07, 0.0)] * 50,
    [(float("nan"), 1, 1, 1)] * 50,
])
def test_bad_samples_are_rejected(rows):
    with pytest.raises(InputError):
        elasticity.fit(rows)


@pytest.mark.parametrize("text", ["", "a,b,c,d\n1,2,3,4\n", "price,quantity,benchmark_yield,supply_shock\n1,2,3\n",
                                  "price,quantity,benchmark_yield,supply_shock\n1,2,x,4\n"])
def test_bad_csv_is_rejected(text):
    with pytest.raises(InputError):
        elasticity.read_csv(text)
