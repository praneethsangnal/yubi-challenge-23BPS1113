"""Compare against QuantLib on randomized bonds (reference values are stored).

Set PARITY_FILE to a freshly generated set for out-of-sample runs.
"""

import json
import os
from pathlib import Path

from helpers import d

from bondpx import pricing
from bondpx.bond import compile_bond

TOLERANCE = {"accrued": 1e-9, "clean": 1e-8, "modified": 1e-8, "convexity": 1e-6, "solved_yield": 1e-9}


def test_quantlib_parity(capsys):
    path = os.environ.get("PARITY_FILE") or Path(__file__).parent / "testdata" / "quantlib_parity.json"
    cases = json.loads(Path(path).read_text())["cases"]
    worst = dict.fromkeys(TOLERANCE, 0.0)
    compared = excluded = 0
    failures = []
    for case in cases:
        if case["clipped_stub"]:  # documented difference, see test_conventions
            excluded += 1
            continue
        compared += 1
        bond = compile_bond(case["sheet"])
        assert [p.start for p in bond.periods] + [bond.periods[-1].end] == [d(x) for x in case["dates"]]
        settle = d(case["settlement"])
        r = pricing.price(bond, None, settle, "yield", case["yield"])
        inverse = pricing.price(bond, None, settle, "clean_price", case["clean"])
        got = {"accrued": (r.accrued_interest, case["accrued"]), "clean": (r.clean_price, case["clean"]),
               "modified": (r.modified_duration, case["modified"]), "convexity": (r.convexity, case["convexity"]),
               "solved_yield": (inverse.yield_, case["yield"])}
        for name, (mine, theirs) in got.items():
            error = abs(mine - theirs)
            worst[name] = max(worst[name], error)
            if not error <= TOLERANCE[name]:
                failures.append((case["sheet"]["id"], name, mine, theirs))
    with capsys.disabled():
        print(f"\nQuantLib parity: {compared} compared, {excluded} excluded; worst "
              + ", ".join(f"{k} {v:.1e}" for k, v in worst.items()))
    assert not failures, failures[:5]
