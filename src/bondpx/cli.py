"""Command line interface."""

import argparse
import json
import os
import platform
import sys
import time
from datetime import date
from pathlib import Path

from . import elasticity, engine, gen, pricing, vector, verify
from .api import make_server
from .curve import Curve
from .schema import InputError, loads, parse_date

SAMPLE_DATE = date(2026, 12, 4)


def read_json(path):
    return loads(Path(path).read_text(encoding="utf-8"))


def load(portfolio_path, market_path):
    return engine.Book(read_json(portfolio_path)), Curve.from_dict(read_json(market_path))


def load_model(path):
    return elasticity.fit(elasticity.read_csv(Path(path).read_text(encoding="utf-8")))


def print_report(report):
    print(f"{'bond':<8}{'settle':>12}{'clean':>11}{'accrued':>9}{'yield%':>9}{'ytw%':>9}{'z bp':>8}"
          f"{'mod dur':>9}{'convexity':>11}{'DV01':>9}")
    for line in report.lines:
        r = line.result
        if r is None:
            print(f"{line.bond_id:<8}  REJECTED: {line.error}")
            continue
        print(f"{r.id:<8}{r.settlement.isoformat():>12}{r.clean_price:>11.4f}{r.accrued_interest:>9.4f}"
              f"{r.yield_ * 100:>9.4f}{r.yield_to_worst * 100:>9.4f}{r.z_spread * 1e4:>8.1f}"
              f"{r.modified_duration:>9.4f}{r.convexity:>11.2f}{r.dv01:>9.5f}")
    t = report.totals
    print(f"priced {t['priced']}, rejected {t['rejected']} | market value {t['market_value']:.2f} | "
          f"DV01 {t['dv01']:.2f} | mod duration {t['value_weighted_modified_duration']:.4f}")


def demo(args):
    data = Path(args.data)
    book, curve = load(data / "portfolio.json", data / "market.json")
    print(f"== 1. Curve bootstrap (valuation {curve.valuation_date})")
    print(f"{'tenor':<7}{'quote%':>9}{'zero%':>9}{'discount factor':>18}")
    for p in curve.points():
        print(f"{p['tenor']:<7}{p['quote'] * 100:>9.4f}{p['zero_rate'] * 100:>9.4f}{p['discount_factor']:>18.8f}")

    print("\n== 2. Sample portfolio")
    report = book.price(curve, curve.valuation_date)
    print_report(report)

    print("\n== 3. Demand elasticity and clearing price")
    model = load_model(data / "demand.csv")
    clearing = model.clearing_price(6e8, 0.07)
    for e in (model.ols, model.iv):
        lo, hi = e.interval
        print(f"{e.method:<5} elasticity {e.elasticity:8.3f}  se {e.std_error:.3f}  95% [{lo:.3f}, {hi:.3f}]")
    print(f"first-stage F {model.first_stage_f:.0f} | to place {clearing['issue_size']:.0f}: clearing price "
          f"{clearing['clearing_price']:.4f} [{clearing['ci95_low']:.4f}, {clearing['ci95_high']:.4f}]")
    instrument = book.instrument(book.positions[0].bond_id)
    at = pricing.price(instrument, curve, instrument.settlement_date(curve.valuation_date),
                       "clean_price", clearing["clearing_price"])
    print(f"{instrument.id} at that clean price yields {at.yield_ * 100:.4f}% (z-spread {at.z_spread * 1e4:.1f} bp)")

    seed = args.seed if args.seed is not None else time.time_ns()
    print(f"\n== 4. Out-of-sample stress: {args.stress} random bonds, seed {seed}")
    stress_curve = Curve.from_dict(gen.market(seed, SAMPLE_DATE))
    document = gen.portfolio(seed, args.stress, SAMPLE_DATE)
    workers = max(2, os.cpu_count() or 2)
    # Separate books, so that neither run inherits the other's compiled bonds.
    start = time.perf_counter()
    serial = engine.Book(document).price(stress_curve, SAMPLE_DATE, 1)
    t1 = time.perf_counter() - start
    stress = engine.Book(document)
    start = time.perf_counter()
    parallel = stress.price(Curve.from_dict(gen.market(seed, SAMPLE_DATE)), SAMPLE_DATE, workers)
    tn = time.perf_counter() - start
    checks = verify.curve_checks(stress_curve, verify.batch(stress, stress_curve, parallel))
    print(f"priced {parallel.totals['priced']}, rejected with a reason {parallel.totals['rejected']}")
    print(f"1 process {t1:.2f}s | {workers} processes {tn:.2f}s ({os.cpu_count()} CPUs)")
    print(f"digest serial   {serial.digest}\ndigest parallel {parallel.digest}")
    print(f"invariants: {checks.checks} checks, {len(checks.violations)} violations")

    if args.out:
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        (out / "report.json").write_text(json.dumps(
            {"portfolio": report.to_dict(), "demand": model.to_dict(), "clearing": clearing, "stress_seed": seed,
             "stress_totals": parallel.totals,
             "invariants": {"checks": checks.checks, "violations": checks.violations[:20]}}, indent=2) + "\n")
    if serial.digest != parallel.digest:
        raise InputError("determinism violated")
    if checks.violations:
        raise InputError(f"invariants violated: {checks.violations[:5]}")
    if not parallel.totals["priced"]:
        raise InputError("nothing priced")
    print("RESULT: PASS")


def price_command(args):
    book, curve = load(args.portfolio, args.market)
    trade = parse_date(args.trade) if args.trade else curve.valuation_date
    report = book.price(curve, trade, args.workers)
    if args.table:
        print_report(report)
    else:
        # dumps uses the C encoder; json.dump to a stream does not.
        print(json.dumps(report.to_dict(), allow_nan=False))


def elasticity_command(args):
    model = load_model(args.data)
    out = {"model": model.to_dict()}
    try:
        out["clearing"] = model.clearing_price(args.size, args.benchmark)
    except InputError as exc:
        out["clearing_error"] = str(exc)
    print(json.dumps(out, indent=2))


def _percentile(ordered, p):
    return ordered[min(len(ordered) - 1, int(p * len(ordered)))]


def bench(args):
    curve = Curve.from_dict(gen.market(args.seed, SAMPLE_DATE))
    document = gen.portfolio(args.seed, args.n, SAMPLE_DATE)
    book = engine.Book(document)
    start = time.perf_counter()
    for ident in book.sheets:
        book.instrument(ident)
    compile_time = time.perf_counter() - start
    print(f"Python {platform.python_version()} {platform.machine()}, {os.cpu_count()} CPUs, {args.n} bonds, seed {args.seed}")
    print(f"compile term sheets: {compile_time:.2f}s ({args.n / compile_time:,.0f} bonds/s)")

    print("\n-- full valuation: yield, risk, z-spread, effective risk")
    latencies = []
    for pos in book.positions:
        s = time.perf_counter()
        book.value_position(curve, SAMPLE_DATE, pos)
        latencies.append((time.perf_counter() - s) * 1e6)
    latencies.sort()
    print("latency per bond (us): " + "  ".join(f"p{p * 100:g} {_percentile(latencies, p):.0f}" for p in (.5, .95, .99, .999)))
    base = None
    cpus = os.cpu_count() or 1
    print("throughput on compiled bonds:")
    for workers in sorted({1, 2, cpus}):
        times = []
        for _ in range(args.rounds):
            s = time.perf_counter()
            report = book.price(curve, SAMPLE_DATE, workers)
            times.append(time.perf_counter() - s)
        rate = len(book.positions) / sorted(times)[len(times) // 2]
        base = base or rate
        print(f"processes {workers:<3} {rate:>10,.0f} bonds/s  speedup {rate / base:.2f}x  priced {report.totals['priced']}"
              f"  digest {report.digest[:16]}")

    for workers in sorted({1, cpus}):
        s = time.perf_counter()
        engine.Book(document).price(curve, SAMPLE_DATE, workers)
        print(f"from raw term sheets, processes {workers}: {len(book.positions) / (time.perf_counter() - s):,.0f} bonds/s")

    print("\n-- yield solve: scalar loop vs NumPy kernel (same cash flows)")
    items = []
    for sheet in document["bonds"]:
        instrument = book.instrument(sheet["id"])
        if instrument.yield_convention not in ("street", "xirr"):
            continue
        try:
            view = instrument.view_at(instrument.settlement_date(SAMPLE_DATE), curve)
        except InputError:
            continue
        items.append((view.flows, pricing.Basis.of(instrument)))
    kernel = vector.FlowBook(items)
    targets = kernel.price([0.085] * kernel.size)[0]
    s = time.perf_counter()
    scalar = [basis.solve_yield(flows, t) for (flows, basis), t in zip(items, targets.tolist())]
    scalar_time = time.perf_counter() - s
    s = time.perf_counter()
    batched = kernel.solve_yields(targets)
    vector_time = time.perf_counter() - s
    worst = max(abs(a - b) for a, b in zip(scalar, batched.tolist()))
    print(f"scalar {kernel.size / scalar_time:>12,.0f} solves/s")
    print(f"numpy  {kernel.size / vector_time:>12,.0f} solves/s  ({scalar_time / vector_time:.1f}x, max yield gap {worst:.1e})")
    s = time.perf_counter()
    for k in range(200):
        kernel.price([0.06 + k * 1e-4] * kernel.size)
    t = time.perf_counter() - s
    print(f"numpy scenario repricing: {200 * kernel.size / t:,.0f} bond prices/s")


def generate(args):
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "market.json").write_text(json.dumps(gen.market(args.seed, SAMPLE_DATE), indent=1))
    (out / "portfolio.json").write_text(json.dumps(gen.portfolio(args.seed, args.n, SAMPLE_DATE)))
    rows = gen.demand(args.seed, 500, -8)
    (out / "demand.csv").write_text(",".join(elasticity.HEADER) + "\n" +
                                    "".join(f"{p:.8f},{q:.2f},{b:.8f},{z:.8f}\n" for p, q, b, z in rows))


def serve(args):
    data = Path(args.data)
    market = read_json(data / "market.json")
    samples = {"market": market, "portfolio": read_json(data / "portfolio.json"),
               "demand_csv": (data / "demand.csv").read_text(), "trade_date": market["valuation_date"]}
    with make_server((args.host, args.port), samples) as server:
        print(f"bondpx console on http://{args.host}:{server.server_address[1]}", flush=True)
        server.serve_forever()


def _bounded(lo, hi):
    def parse(text):
        value = int(text)
        if not lo <= value <= hi:
            raise argparse.ArgumentTypeError(f"must be in [{lo}, {hi}]")
        return value

    return parse


def main(argv=None):
    parser = argparse.ArgumentParser(prog="bondpx", description="Deterministic bond pricing engine")
    sub = parser.add_subparsers(required=True)

    def command(name, func, help_text):
        p = sub.add_parser(name, help=help_text)
        p.set_defaults(func=func)
        return p

    p = command("demo", demo, "end-to-end run on sample data plus fresh random bonds")
    p.add_argument("--data", default="data")
    p.add_argument("--out", help="directory for report.json")
    p.add_argument("--stress", type=_bounded(1, 1_000_000), default=3000)
    p.add_argument("--seed", type=int)
    p = command("price", price_command, "value a portfolio file against a market file")
    p.add_argument("--portfolio", default="data/portfolio.json")
    p.add_argument("--market", default="data/market.json")
    p.add_argument("--trade", help="trade date (default: curve valuation date)")
    p.add_argument("--workers", type=_bounded(0, 256), default=1, help="processes (0 = all CPUs)")
    p.add_argument("--table", action="store_true")
    p = command("elasticity", elasticity_command, "estimate demand elasticity and clearing price")
    p.add_argument("--data", default="data/demand.csv")
    p.add_argument("--size", type=float, default=6e8)
    p.add_argument("--benchmark", type=float, default=0.07)
    p = command("bench", bench, "latency percentiles and throughput")
    p.add_argument("-n", type=_bounded(1, 1_000_000), default=20000)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--rounds", type=_bounded(1, 100), default=3)
    p = command("gen", generate, "write a random market, portfolio and demand data set")
    p.add_argument("-n", type=_bounded(1, 1_000_000), default=1000)
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--out", default="out/gen")
    p = command("serve", serve, "HTTP API and web console")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=_bounded(0, 65535), default=8080)
    p.add_argument("--data", default="data")

    args = parser.parse_args(argv)
    try:
        args.func(args)
    except (InputError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0
