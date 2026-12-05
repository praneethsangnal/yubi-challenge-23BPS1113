# bondpx: High-Precision Bond Pricing Engine

Yubi Engineering Campus Challenge, Problem 1. Praneeth Sangnal, VIT Chennai, 23BPS1113.

Python 3.13. One runtime dependency (NumPy), pinned and hash-locked.

## Run it (one command)

```sh
make run
```

Builds the image (the full test suite runs during the build and a failure fails it),
then runs the end-to-end demo: curve bootstrap, sample portfolio, demand elasticity,
and 3,000 freshly generated random bonds checked for determinism and pricing
invariants. It exits non-zero on any violation. Without `make`:

```sh
docker build -t bondpx . && docker run --rm bondpx
```

Replay a particular random set with `make run SEED=123`.

| Command | What it does |
|---|---|
| `make local` | Same demo in a local virtualenv, no Docker (Python 3.13) |
| `make serve` | Web console on http://localhost:8080 |
| `make test` | Test suite |
| `make fuzz` | 50,000 new random examples per property test (several minutes) |
| `make bench` | Latency percentiles, throughput, NumPy kernel |
| `make parity` | 30,000 new random bonds against QuantLib |

## Execution flow

```
market.json ──► curve.Curve (bootstrap) ─────┐
                                             ▼
portfolio.json ─► bond.compile_bond ─► view_at(settlement) ─► pricing ─► engine report + SHA-256
 (term sheets,     schedule,            buyer's flows,         yield, price, risk,
  calendars)       calendars            accrued, ex-int        z-spread, workouts
demand.csv ──► elasticity.fit (OLS, 2SLS) ─► clearing price ─► pricing ─► clearing yield
```

| Module (`src/bondpx/`) | Responsibility |
|---|---|
| `schema` | Strict validation of untrusted JSON |
| `calendars`, `daycount` | Holiday rolls, 8 day-count rules |
| `bond` | Term sheet, schedule, cash flows at settlement |
| `curve` | Bootstrap from deposit and par quotes, log-linear discount factors |
| `pricing` | Price/yield solve, duration, convexity, DV01, z-spread, key rates |
| `elasticity` | Demand elasticity with robust errors and clearing price |
| `engine`, `verify` | Multi-process batch, digest, invariant checks |
| `vector` | NumPy kernel for batch yield solving and scenario repricing |
| `api`, `web/`, `cli` | HTTP API, web console, command line |
| `gen` | Seeded random markets for stress tests (unused by pricing) |

## CLI

After `make local`:

```sh
export PYTHONPATH=src
.venv/bin/python -m bondpx price --table
.venv/bin/python -m bondpx elasticity --data data/demand.csv --size 6e8 --benchmark 0.07
.venv/bin/python -m bondpx gen -n 1000 --seed 9 --out out/gen
.venv/bin/python -m bondpx price --portfolio out/gen/portfolio.json --market out/gen/market.json --workers 0
```

## HTTP API

| Route | Body |
|---|---|
| `POST /api/price` | `{market, calendars, bond, trade_date, quote_type, quote}` |
| `POST /api/elasticity` | `{csv, issue_size, benchmark_yield}` |
| `GET /api/sample`, `GET /healthz` | |

The server has no authentication and is meant for local or internal use.

## Input conventions

* Rates are decimals (`0.0925` = 9.25%). Prices are per 100 of **outstanding** principal.
* `quote_type`: `clean_price`, `dirty_price`, `yield`, `z_spread` (continuous).
* `day_count`: `ACT/360`, `ACT/365F`, `ACT/ACT-ISDA`, `ACT/ACT-ICMA`, `30/360`, `30U/360`, `30E/360`, `30E/360-ISDA`.
* `frequency`: 1, 2, 3, 4, 6, 12. `business_day_convention`: `UNADJUSTED`, `FOLLOWING`, `MODIFIED_FOLLOWING`, `PRECEDING`, `MODIFIED_PRECEDING`.
* `coupon.type`: `fixed` (with optional `steps`), `floating` (`spread`, `floor`, `cap`, `fixings`; floor defaults to 0), `zero`.
* Optional: `first_coupon_date`, `penultimate_date`, `end_of_month`, `adjust_accrual`, `amortization`, `calls`, `puts`, `record_days` (calendar days before payment), `settlement_lag` (business days), `yield_convention` (`street`, `simple_final`, `xirr`, `continuous`).
* Unknown fields, duplicate keys, NaN and wrong types are rejected. Holidays are input data; the sample calendar is illustrative, not an official exchange calendar.

All sample bonds, market quotes and demand data are fictional or simulated.

## How correctness is checked

* Published ISDA and spreadsheet reference values.
* QuantLib 1.44 on randomized bonds (stored reference set, plus `make parity` for new ones).
* The sample portfolio against `tests/testdata/golden_sample.json`, produced by a separate Go prototype of the same conventions.
* Hypothesis property tests: any input is either refused with a reason or priced consistently.

## Known limits

* Callable bonds get yield-to-call and yield-to-worst, but no option model: effective duration assumes redemption at maturity.
* The curve is single-curve (same curve projects and discounts floaters).
* Elasticity has been validated on simulated data only. On real data the instrument must be justified.
* Output bits are reproducible across runs, worker counts and x86-64 CPUs (the image pins the math library code path). Across CPU architectures expect last-digit differences.
* Parallel batches use `fork`; where it is unavailable (Windows outside Docker) the batch runs in one process.
* ACT/ACT-ICMA front stubs whose notional dates cross a short month differ from QuantLib by design: bondpx keeps the maturity-anchored day of month (see `test_clipped_stub_stays_on_coupon_cycle`).

## Screenshots

![Pricing console](docs/console-pricing.png)
![Elasticity console](docs/console-elasticity.png)
