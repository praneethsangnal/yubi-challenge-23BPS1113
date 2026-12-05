# Submission Header: Problem 1, High-Precision Bond Pricing Engine

**Candidate Name:** Praneeth Sangnal

**Institution & Roll Identifier:** Vellore Institute of Technology Chennai | 23BPS1113

**GitHub Repository Link:** https://github.com/praneethsangnal/yubi-challenge-23BPS1113

**Target Commit Hash:** 3ad910e85d8dc6ba78542d42d1c7fd62d076c906 (code freeze)

## 1. Problem Definition
Turn term sheets and market data into reproducible prices, yields and risk at portfolio speed. Conventions (day counts, stubs, holidays, record dates, amortisation, options) dominate correctness.

## 2. Solution Approach with Use Case
Use case: a debt desk prices a new NCD and its book.
1. Load term sheets, calendars and curve quotes (JSON).
2. Quote any bond by price, yield or z-spread.
3. Read accrued, yields (maturity, call, put, worst), risk and cash flows.
4. Estimate demand elasticity, find the price clearing an issue size, convert to yield.
5. Batch-price the book; bad instruments are rejected with a reason.

**Decisions:** Python for readability; NumPy is the only runtime dependency, QuantLib only a test oracle. Processes, not threads (GIL). Refuse rather than guess: unknown fields, missing fixings, weak instruments.

## 3. User Interface Design
CLI, JSON API, web console: editable term sheet, result cards, charts, cash flows, elasticity table (screenshots in README).

## 4. System Architecture & Technical Approach
- Price: P = Σ CFᵢ(1+y/f)^(−f·tᵢ), plus continuous, XIRR and final-period simple variants; analytic duration and convexity.
- Yield and spread: Newton on log price inside a bisection bracket, so it cannot diverge.
- Curve: deposit and par bootstrap, log-linear discount factors (flat forwards).
- Demand: ln Q = a + ε ln P + b·benchmark + u. Price is endogenous: 2SLS on a supply shock, HC1 errors, delta-method clearing interval.
- Data structures: immutable schedules compiled on first use; sorted curve nodes (binary search); hashed caches of discount factors and shifted curves; holiday sets.
- Batch: forked workers inherit the book, take index ranges, compile and price; results reassemble in input order.
- NumPy kernel: flat cash-flow arrays, `bincount` per bond, vectorised safeguarded Newton.

## 5. Invariants, Concurrency & Edge Conditions
- Identical output bits (SHA-256) for any worker count. A pinned libm path makes FMA and non-FMA x86-64 CPUs agree (checked by emulation); ARM not claimed.
- Yield and z-spread round-trip; clean + accrued = dirty; price falls as yield rises.
- Curve reprices inputs; par bonds and reset-date floaters price at 100.
- No NaN, infinity or non-positive price leaves the engine.
- Workers share no mutable state; one bad bond cannot fail a batch.

156 tests run during image build: month-end drift, leap days, stubs, ex-interest amortisation, extreme and denormal inputs, hostile JSON, weak demand, Hypothesis properties.

## 6. Empirical Benchmarks & Performance Metrics
Environment: 2 vCPU Xeon 2.10 GHz, 7.8 GiB, Linux x86-64, Python 3.13.7, NumPy 2.3.3. Simulated bonds (seed 42), 12-quote curve.

- Price from yield / yield solve (20 flows): 3.7 / 31.5 µs
- Curve bootstrap: 1.2 ms
- Full valuation p50/p99/p99.9: 102/861/1,308 µs
- Compiled batch, 1→2 processes: 6.2k→9.4k bonds/s
- From raw term sheets, 1→2 processes: 3.3k→5.9k bonds/s
- Yield solve, scalar→NumPy: 20k→282k/s
- NumPy scenario repricing: 2.5M bonds/s

QuantLib 1.44: 1,499 stored plus 89,778 fresh bonds agree on price within 1.5e-12; 223 ICMA stubs excluded (QuantLib's notional dates drift after short months). 2SLS, 1,000 simulations (true ε = −8): mean −8.008, 95% coverage 0.950; biased OLS −6.82.

## 7. Trade-Off Analysis & Scalability Limits
- Readability over speed: a Go prototype valued a bond about six times faster.
- Space for speed: schedules, discounts and shifted curves cached.
- Processes avoid the GIL but pay to pickle results back.
- float64, not decimal: settlement-grade cash rounding is out of scope.
- NumPy kernel covers street and XIRR bases; the scalar engine is the reference.
- No option model: callables get yield-to-worst, not option-adjusted spread.

At 10× (200,000 bonds, file to report): about 40 s, 2.4 GiB. Bottlenecks: compile plus valuation 31 s (including serial result unpickling), JSON encode 3 s, decode 2 s. Fix: more cores; columnar results instead of pickled objects; curve discounting in the NumPy kernel; streamed NDJSON; sharding across nodes.

## 8. AI Assistance Audit Log
Tool: Claude (Claude Sonnet 5.5, Anthropic) generated code, tests and this write-up: a Go prototype, then this Python port at my request. Flaws in its output:
1. **Crash on price 5e-324.** Hypothesis found division by zero: an absolute tolerance accepted a modelled price of zero. Made relative; regression test added.
2. **Effective convexity amplified solver error** (second difference ÷ 1e-8 against the quoted price). Now uses the model price.
3. **Misleading speed-up:** the demo's parallel run inherited the serial run's compiled bonds, showing 3× on 2 CPUs. Each now gets a fresh book.
4. **Fragile determinism plan:** a planned golden digest depended on the CPU (bits changed with libm's FMA path disabled). Pinned the path; golden values now compared by tolerance.
