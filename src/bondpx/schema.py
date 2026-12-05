"""Strict validation of untrusted JSON documents.

Python is permissive where a pricing engine must not be: ``json`` accepts NaN,
``True`` is an ``int`` and unknown keys are silently ignored. Every external
document goes through these helpers so a typo fails loudly instead of
mispricing.
"""

import json
import math
from datetime import date

MIN_YEAR, MAX_YEAR = 1900, 2200


class InputError(ValueError):
    """The caller supplied something the engine refuses to price."""


def _reject_constant(name):
    raise InputError(f"invalid JSON: {name} is not a number")


def _unique_keys(pairs):
    out = dict(pairs)
    if len(out) != len(pairs):
        raise InputError("invalid JSON: duplicate key")
    return out


def loads(text):
    """Parse one JSON document, rejecting NaN, Infinity and duplicate keys."""
    try:
        return json.loads(text, parse_constant=_reject_constant, object_pairs_hook=_unique_keys)
    except InputError:
        raise
    except (ValueError, RecursionError) as exc:
        raise InputError(f"invalid JSON: {exc}") from None


def obj(value, name, required=(), optional=()):
    """Check value is an object with exactly the allowed keys."""
    if not isinstance(value, dict):
        raise InputError(f"{name}: expected an object")
    unknown = set(value) - set(required) - set(optional)
    if unknown:
        raise InputError(f"{name}: unknown field(s) {sorted(unknown)}")
    missing = [k for k in required if k not in value]
    if missing:
        raise InputError(f"{name}: missing field(s) {missing}")
    return value


def array(value, name, limit):
    if value is None:
        return []
    if not isinstance(value, list):
        raise InputError(f"{name}: expected an array")
    if len(value) > limit:
        raise InputError(f"{name}: more than {limit} entries")
    return value


def number(value, name, lo=-math.inf, hi=math.inf):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InputError(f"{name}: expected a number")
    try:
        value = float(value)
    except OverflowError:
        raise InputError(f"{name}: number too large") from None
    if not math.isfinite(value) or not lo <= value <= hi:
        raise InputError(f"{name}: {value} outside [{lo}, {hi}]")
    return value


def integer(value, name, lo, hi):
    if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi:
        raise InputError(f"{name}: expected an integer in [{lo}, {hi}]")
    return value


def boolean(value, name):
    if not isinstance(value, bool):
        raise InputError(f"{name}: expected true or false")
    return value


def string(value, name):
    if not isinstance(value, str):
        raise InputError(f"{name}: expected a string")
    return value


def parse_date(value, name="date"):
    """Parse a strict YYYY-MM-DD date."""
    s = string(value, name)
    digits = s[:4] + s[5:7] + s[8:]
    if len(s) != 10 or s[4] != "-" or s[7] != "-" or not (digits.isascii() and digits.isdigit()):
        raise InputError(f"{name}: {s!r} is not YYYY-MM-DD")
    try:
        out = date(int(s[:4]), int(s[5:7]), int(s[8:]))
    except ValueError:
        raise InputError(f"{name}: {s!r} is not a real date") from None
    if not MIN_YEAR <= out.year <= MAX_YEAR:
        raise InputError(f"{name}: year outside [{MIN_YEAR}, {MAX_YEAR}]")
    return out


def optional_date(doc, key, name):
    value = doc.get(key)
    return None if value in (None, "") else parse_date(value, f"{name}.{key}")
