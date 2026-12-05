"""Re-check pricing invariants on a finished batch, including freshly generated bonds."""

from . import pricing


class Summary:
    def __init__(self):
        self.checks = 0
        self.violations = []

    def check(self, ok, message):
        self.checks += 1
        if not ok:
            self.violations.append(message)


def _near(a, b, tol):
    return abs(a - b) <= tol * max(1.0, abs(b))


def batch(book, curve, report, summary=None):
    s = summary or Summary()
    for line in report.lines:
        r = line.result
        if r is None:
            continue
        instrument = book.instrument(r.id)
        flows = instrument.view_at(r.settlement, curve).flows
        basis = pricing.Basis.of(instrument)
        dirty = basis.value(flows, r.yield_)[0]
        s.check(_near(dirty, r.dirty_price, 1e-8), f"{r.id}: yield does not reprice")
        s.check(_near(r.clean_price + r.accrued_interest, r.dirty_price, 1e-12), f"{r.id}: clean+accrued != dirty")
        h = 1e-5
        up, down = basis.value(flows, r.yield_ + h)[0], basis.value(flows, r.yield_ - h)[0]
        s.check(up <= dirty <= down, f"{r.id}: price not decreasing in yield")
        s.check(_near((down - up) / (2 * h * dirty), r.modified_duration, 1e-5), f"{r.id}: duration vs finite difference")
        s.check(r.modified_duration >= 0 and r.convexity >= 0, f"{r.id}: negative duration or convexity")
        s.check(r.yield_to_worst <= r.yield_ + 1e-12, f"{r.id}: yield to worst above yield to maturity")
        if r.has_curve:
            again = pricing.price(instrument, curve, r.settlement, "z_spread", r.z_spread)
            s.check(_near(again.dirty_price, r.dirty_price, 1e-8), f"{r.id}: z-spread does not round-trip")
    return s


def curve_checks(curve, summary=None):
    s = summary or Summary()
    for i, error in enumerate(curve.repricing_errors()):
        s.check(abs(error) < 1e-10, f"quote {i}: repricing error {error}")
    for point in curve.points():
        s.check(point["discount_factor"] > 0, f"{point['tenor']}: non-positive discount factor")
    return s
