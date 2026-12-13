"""Turning raw strings into typed values. Used by the checks and by the build, so both agree exactly.

Every function here is pure: no database, no I/O. See openapi.yaml "Converting values" for the contract.
"""
from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from typing import Any

from .design import Column

_INTEGER = re.compile(r"[+-]?[0-9]+", re.ASCII)
_DECIMAL = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)", re.ASCII)
_LEADING_ZERO = re.compile(r"[+-]?0[0-9]", re.ASCII)
_TRUE = frozenset({"y", "yes", "true", "t", "1"})
_FALSE = frozenset({"n", "no", "false", "f", "0"})
_MONTHS = {m: i for i, m in enumerate(
    ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"), start=1)}

# format -> (regex, which group is day / month / year)
_DATE_FORMATS: dict[str, tuple[re.Pattern, str]] = {
    "DD/MM/YYYY": (re.compile(r"([0-9]{2})/([0-9]{2})/([0-9]{4})", re.ASCII), "dmy"),
    "MM/DD/YYYY": (re.compile(r"([0-9]{2})/([0-9]{2})/([0-9]{4})", re.ASCII), "mdy"),
    "DD-MM-YYYY": (re.compile(r"([0-9]{2})-([0-9]{2})-([0-9]{4})", re.ASCII), "dmy"),
    "MM-DD-YYYY": (re.compile(r"([0-9]{2})-([0-9]{2})-([0-9]{4})", re.ASCII), "mdy"),
    "YYYY-MM-DD": (re.compile(r"([0-9]{4})-([0-9]{2})-([0-9]{2})", re.ASCII), "ymd"),
    "DD-Mon-YYYY": (re.compile(r"([0-9]{2})-([A-Z][a-z]{2})-([0-9]{4})", re.ASCII), "dMy"),
}
# Formats where day and month are both numbers, so a value can be read either way.
SWAPPABLE_FORMATS = frozenset({"DD/MM/YYYY", "MM/DD/YYYY", "DD-MM-YYYY", "MM-DD-YYYY"})


class CannotConvert(ValueError):
    """The value is not empty but does not convert to the column's type."""


def as_text(raw: Any) -> str | None:
    """Raw JSON value -> trimmed string, or None when missing. Schools send strings, but be tolerant."""
    if raw is None:
        return None
    if isinstance(raw, bool):
        return "true" if raw else "false"
    return str(raw).strip()


def is_empty(value: str | None, column: Column) -> bool:
    """Missing, only whitespace, or one of the column's empty_values (after trimming)."""
    if value is None or value == "":
        return True
    return value in {v.strip() for v in column.empty_values}


def has_leading_zero(value: str) -> bool:
    """'000123' and '07.5' do; '0' and '0.5' don't."""
    return _LEADING_ZERO.match(value) is not None


def _date_parts(value: str, fmt: str) -> tuple[int, int, int]:
    """Return (year, month, day) as written, without checking the calendar."""
    try:
        pattern, order = _DATE_FORMATS[fmt]
    except KeyError:
        raise CannotConvert(f"unknown date format {fmt!r}") from None
    m = pattern.fullmatch(value)
    if not m:
        raise CannotConvert(f"{value!r} does not match {fmt}")
    a, b, c = m.groups()
    if order == "dmy":
        return int(c), int(b), int(a)
    if order == "mdy":
        return int(c), int(a), int(b)
    if order == "ymd":
        return int(a), int(b), int(c)
    if b not in _MONTHS:  # dMy
        raise CannotConvert(f"{value!r}: unknown month {b!r}")
    return int(c), _MONTHS[b], int(a)


def parse_date(value: str, fmt: str) -> date:
    year, month, day = _date_parts(value, fmt)
    try:
        return date(year, month, day)
    except ValueError:
        raise CannotConvert(f"{value!r} is not a real date") from None


def is_ambiguous_date(value: str, fmt: str) -> bool:
    """True when a value that converts with `fmt` is also a real date with day and month swapped."""
    if fmt not in SWAPPABLE_FORMATS:
        return False
    year, month, day = _date_parts(value, fmt)
    try:
        date(year, day, month)
    except ValueError:
        return False
    return True


def convert(value: str, column: Column) -> Any:
    """Convert a trimmed, non-empty string to the column's type. Raises CannotConvert."""
    t = column.type
    if t == "text":
        return value
    if t == "integer":
        if not _INTEGER.fullmatch(value):
            raise CannotConvert(f"{value!r} is not an integer")
        return int(value)
    if t == "decimal":
        if not _DECIMAL.fullmatch(value):
            raise CannotConvert(f"{value!r} is not a decimal")
        return Decimal(value)
    if t == "boolean":
        low = value.lower()
        if low in _TRUE:
            return True
        if low in _FALSE:
            return False
        raise CannotConvert(f"{value!r} is not a boolean")
    if t == "date":
        return parse_date(value, column.format or "")
    raise CannotConvert(f"unknown type {t!r}")
