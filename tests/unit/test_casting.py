from datetime import date
from decimal import Decimal

import pytest

from schoolsync.rules import casting
from schoolsync.rules.casting import CannotConvert
from schoolsync.rules.design import Column


def col(type_="text", fmt=None, empty_values=()):
    return Column("X", "other", type_, True, False, format=fmt, empty_values=tuple(empty_values))


@pytest.mark.parametrize("raw,expected", [("-12", -12), ("0078", 78), ("+5", 5), ("0", 0)])
def test_integer_converts(raw, expected):
    assert casting.convert(raw, col("integer")) == expected


@pytest.mark.parametrize("raw", ["1,000", "7.0", "12a", "", "١٢"])
def test_integer_refuses(raw):
    with pytest.raises(CannotConvert):
        casting.convert(raw, col("integer"))


@pytest.mark.parametrize("raw,expected", [("78.5", Decimal("78.5")), (".5", Decimal("0.5")), ("100", Decimal(100)),
                                          ("-0.25", Decimal("-0.25"))])
def test_decimal_converts(raw, expected):
    assert casting.convert(raw, col("decimal")) == expected


@pytest.mark.parametrize("raw", ["78.", "1e3", "NaN", "Infinity", "7,5"])
def test_decimal_refuses(raw):
    with pytest.raises(CannotConvert):
        casting.convert(raw, col("decimal"))


@pytest.mark.parametrize("raw,expected", [("Y", True), ("yes", True), ("TRUE", True), ("t", True), ("1", True),
                                          ("n", False), ("No", False), ("false", False), ("F", False), ("0", False)])
def test_boolean(raw, expected):
    assert casting.convert(raw, col("boolean")) is expected


def test_boolean_refuses_other_words():
    with pytest.raises(CannotConvert):
        casting.convert("present", col("boolean"))


@pytest.mark.parametrize("fmt,raw,expected", [
    ("DD/MM/YYYY", "15/06/2026", date(2026, 6, 15)),
    ("MM/DD/YYYY", "06/15/2026", date(2026, 6, 15)),
    ("DD-MM-YYYY", "15-06-2026", date(2026, 6, 15)),
    ("MM-DD-YYYY", "06-15-2026", date(2026, 6, 15)),
    ("YYYY-MM-DD", "2026-06-15", date(2026, 6, 15)),
    ("DD-Mon-YYYY", "05-Jul-2026", date(2026, 7, 5)),
])
def test_dates(fmt, raw, expected):
    assert casting.convert(raw, col("date", fmt)) == expected


@pytest.mark.parametrize("fmt,raw", [
    ("DD/MM/YYYY", "31/02/2026"),   # not a real day
    ("DD/MM/YYYY", "15-06-2026"),   # wrong separator
    ("DD/MM/YYYY", "5/6/2026"),     # format must match exactly
    ("YYYY-MM-DD", "2026-13-01"),
    ("DD-Mon-YYYY", "05-Jly-2026"),
])
def test_dates_refused(fmt, raw):
    with pytest.raises(CannotConvert):
        casting.convert(raw, col("date", fmt))


def test_empty_rules():
    c = col(empty_values=["AB", " NA "])
    assert casting.is_empty(None, c)
    assert casting.is_empty(casting.as_text("   "), c)
    assert casting.is_empty(casting.as_text(" AB "), c)
    assert casting.is_empty("NA", c)
    assert not casting.is_empty("ab", c)  # empty_values match exactly
    assert not casting.is_empty("0", c)


@pytest.mark.parametrize("raw,expected", [("000123", True), ("07.5", True), ("-01", True),
                                          ("0", False), ("0.5", False), ("123", False)])
def test_leading_zeros(raw, expected):
    assert casting.has_leading_zero(raw) is expected


@pytest.mark.parametrize("fmt,raw,expected", [
    ("DD/MM/YYYY", "05/07/2026", True),    # also 7 May
    ("DD/MM/YYYY", "15/07/2026", False),   # month 15 does not exist
    ("MM-DD-YYYY", "12-11-2026", True),
    ("YYYY-MM-DD", "2026-05-07", False),   # year first: never ambiguous
])
def test_ambiguous_dates(fmt, raw, expected):
    assert casting.is_ambiguous_date(raw, fmt) is expected
