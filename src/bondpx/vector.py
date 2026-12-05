"""NumPy kernel: price and solve thousands of bonds at once.

The scalar engine in ``pricing`` is the reference. This kernel handles the
street-compounded and XIRR bases and is tested against it. All flows are
packed into flat arrays; ``owner[i]`` names the bond of flow i, and
``np.bincount`` does the per-bond sums.
"""

import numpy as np


class FlowBook:
    def __init__(self, views_and_bases):
        """views_and_bases: iterable of (flows, Basis) with a compounded basis."""
        times, amounts, owner, freq = [], [], [], []
        for i, (flows, basis) in enumerate(views_and_bases):
            if basis.convention not in ("street", "xirr"):
                raise ValueError(f"vector kernel does not handle {basis.convention}")
            freq.append(basis.frequency)
            for f in flows:
                times.append(f.time)
                amounts.append(f.amount)
                owner.append(i)
        self.size = len(freq)
        self.freq = np.array(freq, dtype=float)
        self.owner = np.array(owner, dtype=np.intp)
        self.times = np.array(times, dtype=float)
        self.amounts = np.array(amounts, dtype=float)
        self._periods = self.freq[self.owner] * self.times

    def price(self, yields):
        """Dirty price and dP/dy for each bond."""
        u = np.asarray(yields, dtype=float) / self.freq
        with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
            pv = self.amounts * np.exp(-self._periods * np.log1p(u)[self.owner])
            p = np.bincount(self.owner, pv, self.size)
            d1 = -np.bincount(self.owner, self.times * pv, self.size) / (1 + u)
        return p, d1

    def solve_yields(self, dirty, tolerance=1e-12):
        """Safeguarded Newton, all bonds together. Unsolved entries are NaN."""
        target = np.asarray(dirty, dtype=float)
        lo = -0.5 * self.freq  # prices needing yields outside [lo, hi] stay NaN
        hi = np.full(self.size, 1e3)
        p_lo, p_hi = self.price(lo)[0], self.price(hi)[0]
        feasible = (target > 0) & (p_lo >= target) & (p_hi <= target)
        x = np.full(self.size, 0.05)
        done = ~feasible
        for _ in range(100):
            p, d1 = self.price(x)
            done |= np.abs(p - target) <= tolerance * np.abs(target)
            if done.all():
                break
            lo = np.where(p > target, x, lo)
            hi = np.where(p <= target, x, hi)
            with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
                step = x - (np.log(p) - np.log(target)) * p / d1
            inside = (step > lo) & (step < hi)
            x = np.where(done, x, np.where(inside, step, 0.5 * (lo + hi)))
        p = self.price(x)[0]
        good = feasible & (np.abs(p - target) <= 1e-8 * np.maximum(1.0, np.abs(target)))
        return np.where(good, x, np.nan)
