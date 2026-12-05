"""Portfolio loading and parallel batch valuation with order-independent output."""

import gc
import hashlib
import math
import multiprocessing
import os
import struct
from contextlib import contextmanager
from typing import NamedTuple

from . import pricing
from .bond import compile_bond
from .calendars import Calendar
from .schema import InputError, array, number, obj, optional_date, string


class Position(NamedTuple):
    bond_id: str
    quote_type: str
    quote: float
    face_held: float = 0.0  # original face amount
    trade_date: object = None


class Line(NamedTuple):
    """Outcome for one position: a result or an error, never both."""

    bond_id: str
    result: object = None
    market_value: float = 0.0
    position_dv01: float = 0.0
    error: str = ""

    def to_dict(self):
        if self.result is None:
            return {"bond_id": self.bond_id, "error": self.error}
        return {"bond_id": self.bond_id, "result": self.result.to_dict(),
                "market_value": self.market_value, "position_dv01": self.position_dv01}


class Report(NamedTuple):
    lines: list
    totals: dict
    digest: str  # SHA-256 over the raw bits of every output

    def to_dict(self):
        return {"lines": [line.to_dict() for line in self.lines], "totals": self.totals, "digest": self.digest}


def load_calendars(doc):
    doc = {} if doc is None else doc
    if not isinstance(doc, dict):
        raise InputError("calendars: expected an object")
    return {name: Calendar.from_dict(spec, f"calendars.{name}") for name, spec in doc.items()}


@contextmanager
def _collector_paused():
    """A batch allocates millions of acyclic objects; generational GC passes
    over them cost about a quarter of the run and can never free anything."""
    enabled = gc.isenabled()
    gc.disable()
    try:
        yield
    finally:
        if enabled:
            gc.enable()


class Book:
    """A validated portfolio. A bad term sheet fails only its own positions.

    Bonds compile on first use and are cached, so that in a parallel run the
    workers compile them too instead of waiting on one serial compile.
    """

    def __init__(self, doc):
        obj(doc, "portfolio", ("bonds", "positions"), ("calendars",))
        self.calendars = load_calendars(doc.get("calendars"))
        self.sheets = {}
        self._compiled = {}  # id -> Instrument, or the reason it was refused
        for sheet in array(doc["bonds"], "bonds", 1_000_000):
            ident = string(sheet.get("id") if isinstance(sheet, dict) else None, "bond id")
            if ident in self.sheets:
                raise InputError(f"duplicate bond id {ident!r}")
            self.sheets[ident] = sheet
        self.positions = []
        for p in array(doc["positions"], "positions", 1_000_000):
            obj(p, "position", ("bond_id", "quote_type", "quote"), ("face_held", "trade_date"))
            self.positions.append(Position(
                string(p["bond_id"], "bond_id"), string(p["quote_type"], "quote_type"),
                number(p["quote"], "quote"), number(p.get("face_held", 0), "face_held", 0, 1e15),
                optional_date(p, "trade_date", "position")))

    def instrument(self, ident):
        out = self._compiled.get(ident)
        if out is None:
            if ident not in self.sheets:
                raise InputError(f"unknown bond id {ident!r}")
            try:
                out = compile_bond(self.sheets[ident], self.calendars)
            except InputError as exc:
                out = str(exc)
            self._compiled[ident] = out
        if isinstance(out, str):
            raise InputError(out)
        return out

    def value_position(self, curve, trade, pos):
        try:
            instrument = self.instrument(pos.bond_id)
            settle = instrument.settlement_date(pos.trade_date or trade)
            res = pricing.price(instrument, curve, settle, pos.quote_type, pos.quote)
        except InputError as exc:
            return Line(pos.bond_id, error=str(exc))
        except Exception as exc:  # a bug on one bond must not take down the batch
            return Line(pos.bond_id, error=f"internal error: {type(exc).__name__}: {exc}")
        current = pos.face_held * res.outstanding_factor
        return Line(pos.bond_id, res, current * res.dirty_price / 100, current * res.dv01 / 100)

    def price(self, curve, trade, workers=1):
        """Value every position. Output is identical for any worker count."""
        n = len(self.positions)
        workers = workers or os.cpu_count() or 1
        with _collector_paused():
            if workers <= 1 or n < 2 or "fork" not in multiprocessing.get_all_start_methods():
                lines = [self.value_position(curve, trade, p) for p in self.positions]
            else:
                lines = self._price_forked(curve, trade, workers)
            return Report(lines, *_summarise(lines))

    def _price_forked(self, curve, trade, workers):
        # Forked workers inherit the book, so only index ranges go in
        # and only results come back. Ranges are reassembled in input order.
        global _JOB
        n = len(self.positions)
        size = max(1, n // (workers * 8))
        ranges = [(i, min(i + size, n)) for i in range(0, n, size)]
        _JOB = (self, curve, trade)
        try:
            with multiprocessing.get_context("fork").Pool(workers) as pool:
                chunks = pool.map(_price_range, ranges, chunksize=1)
        finally:
            _JOB = None
        return [line for chunk in chunks for line in chunk]


_JOB = None


def _price_range(bounds):
    book, curve, trade = _JOB
    return [book.value_position(curve, trade, p) for p in book.positions[bounds[0]:bounds[1]]]


def _summarise(lines):
    h = hashlib.sha256()
    priced = [line for line in lines if line.result is not None]
    for line in lines:
        h.update(f"{len(line.bond_id)}:{line.bond_id}|".encode("utf-8", "surrogatepass"))
        r = line.result
        if r is None:
            h.update(f"E:{line.error}|".encode("utf-8", "surrogatepass"))
            continue
        values = [*r.numbers(), line.market_value, line.position_dv01]
        for _, when, y in r.workouts:
            values += (when.toordinal(), y)
        h.update(struct.pack(f"<{len(values)}d", *values))
    market_value = math.fsum(line.market_value for line in priced)
    totals = {"priced": len(priced), "rejected": len(lines) - len(priced), "market_value": market_value,
              "dv01": math.fsum(line.position_dv01 for line in priced),
              "value_weighted_modified_duration": 0.0, "value_weighted_convexity": 0.0}
    if market_value > 0:
        totals["value_weighted_modified_duration"] = math.fsum(
            l.result.modified_duration * l.market_value for l in priced) / market_value
        totals["value_weighted_convexity"] = math.fsum(
            l.result.convexity * l.market_value for l in priced) / market_value
    return totals, h.hexdigest()
