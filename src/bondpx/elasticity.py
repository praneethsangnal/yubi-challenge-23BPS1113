"""Price elasticity of demand for a bond.

Model:  ln Q = a + e ln P + b (benchmark yield) + u

Price and quantity are set together, so ln P is correlated with the demand
shock u and ordinary least squares is biased. Two-stage least squares uses a
supply-side instrument that moves price but does not enter demand. Both are
reported so the bias is visible.
"""

import csv
import io
import math
from dataclasses import dataclass

import numpy as np

from .schema import InputError

HEADER = ("price", "quantity", "benchmark_yield", "supply_shock")
Z95 = 1.959963984540054
MIN_ROWS, MAX_ROWS = 20, 2_000_000
WEAK_F = 10.0  # Staiger-Stock rule of thumb


@dataclass(frozen=True)
class Estimate:
    method: str
    beta: np.ndarray  # [intercept at means, elasticity, benchmark]
    cov: np.ndarray  # heteroskedasticity-robust (HC1)

    @property
    def elasticity(self):
        return float(self.beta[1])

    @property
    def std_error(self):
        return math.sqrt(self.cov[1, 1])

    @property
    def interval(self):
        return self.elasticity - Z95 * self.std_error, self.elasticity + Z95 * self.std_error

    def to_dict(self):
        lo, hi = self.interval
        return {"method": self.method, "elasticity": self.elasticity, "std_error": self.std_error,
                "ci95_low": lo, "ci95_high": hi}


def _regress(method, fitted, actual, y):
    """Least squares of y on ``fitted`` (instrumented) with residuals on ``actual``."""
    gram = fitted.T @ fitted
    scale = np.sqrt(np.diag(gram))
    if not np.all(scale > 0):
        raise InputError(f"{method}: a regressor has no variation")
    unit = gram / np.outer(scale, scale)
    if not np.linalg.cond(unit) < 1e10:
        raise InputError(f"{method}: regressors are collinear")
    inverse = np.linalg.inv(unit) / np.outer(scale, scale)
    beta = inverse @ (fitted.T @ y)
    residual = y - actual @ beta
    meat = (fitted * residual[:, None] ** 2).T @ fitted
    n, k = fitted.shape
    return Estimate(method, beta, inverse @ meat @ inverse.T * n / (n - k))


@dataclass(frozen=True)
class Model:
    observations: int
    ols: Estimate
    iv: Estimate
    first_stage_f: float
    means: tuple  # (ln P, benchmark, ln Q)

    @property
    def weak_instrument(self):
        return not self.first_stage_f >= WEAK_F

    def demand(self, price, benchmark):
        """Expected quantity at a price and benchmark yield (2SLS)."""
        mean_p, mean_b, mean_q = self.means
        b = self.iv.beta
        return math.exp(mean_q + b[0] + b[1] * (math.log(price) - mean_p) + b[2] * (benchmark - mean_b))

    def clearing_price(self, size, benchmark):
        """Price at which expected demand equals ``size``, with a delta-method interval.

        Refuses when the data cannot show that demand slopes downward.
        """
        if not 0 < size < math.inf or not math.isfinite(benchmark):
            raise InputError("issue size must be positive and benchmark finite")
        if self.weak_instrument:
            raise InputError(f"instrument too weak (first-stage F {self.first_stage_f:.1f} < {WEAK_F:.0f})")
        lo, hi = self.iv.interval
        if not hi < 0:
            raise InputError(f"elasticity 95% interval [{lo:.3f}, {hi:.3f}] includes zero or more")
        mean_p, mean_b, mean_q = self.means
        a, e, c = self.iv.beta
        b = benchmark - mean_b
        g = (math.log(size) - mean_q - a - c * b) / e
        gradient = np.array([-1 / e, -g / e, -b / e])
        se = math.sqrt(gradient @ self.iv.cov @ gradient)
        try:
            price, low, high = (math.exp(mean_p + v) for v in (g, g - Z95 * se, g + Z95 * se))
        except OverflowError:
            raise InputError("clearing price is far outside the observed range") from None
        return {"issue_size": size, "clearing_price": price, "ci95_low": low, "ci95_high": high}

    def to_dict(self):
        return {"observations": self.observations, "ols": self.ols.to_dict(),
                "two_stage_least_squares": self.iv.to_dict(), "first_stage_f": self.first_stage_f,
                "weak_instrument": self.weak_instrument}


def fit(rows):
    """Fit both estimators to rows of (price, quantity, benchmark_yield, supply_shock)."""
    data = np.asarray(rows, dtype=float)
    if data.ndim != 2 or data.shape[1] != 4 or not MIN_ROWS <= len(data) <= MAX_ROWS:
        raise InputError(f"elasticity: need {MIN_ROWS} to {MAX_ROWS} rows of 4 values")
    if not np.isfinite(data).all() or not (data[:, :2] > 0).all():
        raise InputError("elasticity: values must be finite, with positive price and quantity")
    log_p, log_q = np.log(data[:, 0]), np.log(data[:, 1])
    means = float(log_p.mean()), float(data[:, 2].mean()), float(log_q.mean())
    one = np.ones(len(data))
    p, q = log_p - means[0], log_q - means[2]
    bench = data[:, 2] - means[1]
    supply = data[:, 3] - data[:, 3].mean()
    x = np.column_stack([one, p, bench])
    w = np.column_stack([one, supply, bench])
    ols = _regress("ols", x, x, q)
    first = _regress("first_stage", w, w, p)
    if not first.std_error > 0:
        raise InputError("elasticity: first stage is degenerate")
    f_stat = (first.elasticity / first.std_error) ** 2  # coefficient on the instrument
    iv = _regress("2sls", np.column_stack([one, w @ first.beta, bench]), x, q)
    return Model(len(data), ols, iv, f_stat, means)


def read_csv(text):
    reader = csv.reader(io.StringIO(text))
    try:
        if tuple(next(reader, ())) != HEADER:
            raise InputError(f"elasticity: header must be {','.join(HEADER)!r}")
        rows = []
        for line, record in enumerate(reader, start=2):
            if not record:
                continue
            if len(record) != 4 or len(rows) >= MAX_ROWS:
                raise InputError(f"elasticity: row {line}: want 4 columns and at most {MAX_ROWS} rows")
            rows.append([float(v) for v in record])
    except (csv.Error, ValueError) as exc:
        if isinstance(exc, InputError):
            raise
        raise InputError(f"elasticity: {exc}") from None
    return rows
