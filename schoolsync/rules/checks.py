"""Checking an AI suggestion against a dataset's raw rows. Pure: rows go in, check results come out.

The caller streams rows in (source_file, source_row) order; `SuggestionChecker` keeps counters and the
first few failing rows, so memory stays small however large the dataset is (except the set of IDs seen,
which `id_unique` needs).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

from . import casting
from .casting import CannotConvert
from .design import NUMERIC_TYPES, Column

TYPE_CAST_MAX_FAILURE_RATE = 0.001  # 0.1%
SAMPLE_SIZE = 10

# Checks about the data itself: a person can't approve their way past these.
DATA_CHECKS = frozenset({"column_exists", "type_cast", "not_empty", "id_present", "id_not_empty", "id_unique"})
# Checks that ask for judgement: a person's approval accepts them.
JUDGEMENT_CHECKS = frozenset({"leading_zeros", "date_ambiguous"})


@dataclass(frozen=True)
class RawRow:
    source_file: str
    source_row: int
    data: dict[str, Any]


@dataclass
class _Counter:
    check: str
    column: str | None
    checked: int = 0
    failed: int = 0
    samples: list[dict] = field(default_factory=list)

    def fail(self, row: RawRow) -> None:
        self.failed += 1
        if len(self.samples) < SAMPLE_SIZE:
            self.samples.append({"source_file": row.source_file, "source_row": row.source_row})

    def result(self, passed: bool) -> dict:
        return {
            "check": self.check,
            "column": self.column,
            "passed": passed,
            "checked": self.checked,
            "failed": self.failed,
            "failure_rate": (self.failed / self.checked) if self.checked else 0.0,
            "sample_rows": self.samples,
        }


class SuggestionChecker:
    """Feed every raw row with `add`, then read `results()`."""

    def __init__(self, columns: list[Column]):
        self.columns = columns
        self.id_cols = [c for c in columns if c.part_of_id]
        self.rows = 0
        self._exists = {c.source_name: _Counter("column_exists", c.source_name, checked=1) for c in columns}
        self._seen_key = {c.source_name: False for c in columns}
        self._cast = {c.source_name: _Counter("type_cast", c.source_name) for c in columns if c.type != "text"}
        self._zeros = {c.source_name: _Counter("leading_zeros", c.source_name)
                       for c in columns if c.type in NUMERIC_TYPES}
        self._ambiguous = {c.source_name: _Counter("date_ambiguous", c.source_name)
                           for c in columns if c.type == "date" and c.format in casting.SWAPPABLE_FORMATS}
        self._not_empty = {c.source_name: _Counter("not_empty", c.source_name)
                           for c in columns if not c.can_be_empty}
        self._id_not_empty = _Counter("id_not_empty", None)
        self._id_unique = _Counter("id_unique", None)
        self._ids_seen: set[tuple[str, ...]] = set()

    def add(self, row: RawRow) -> None:
        self.rows += 1
        for c in self.columns:
            name = c.source_name
            if name in row.data:
                self._seen_key[name] = True
            value = casting.as_text(row.data.get(name))
            empty = casting.is_empty(value, c)
            if name in self._not_empty:
                self._not_empty[name].checked += 1
                if empty:
                    self._not_empty[name].fail(row)
            if empty:
                continue
            if name in self._zeros:
                self._zeros[name].checked += 1
                if casting.has_leading_zero(value):
                    self._zeros[name].fail(row)
            if name in self._cast:
                self._cast[name].checked += 1
                try:
                    casting.convert(value, c)
                except CannotConvert:
                    self._cast[name].fail(row)
                    continue
                if name in self._ambiguous:
                    self._ambiguous[name].checked += 1
                    if casting.is_ambiguous_date(value, c.format):
                        self._ambiguous[name].fail(row)

        if self.id_cols:
            self._id_not_empty.checked += 1
            key = []
            for c in self.id_cols:
                value = casting.as_text(row.data.get(c.source_name))
                if casting.is_empty(value, c):
                    self._id_not_empty.fail(row)
                    return
                key.append(value)
            self._id_unique.checked += 1
            ident = tuple(key)
            if ident in self._ids_seen:
                self._id_unique.fail(row)
            else:
                self._ids_seen.add(ident)

    def add_all(self, rows: Iterable[RawRow]) -> "SuggestionChecker":
        for r in rows:
            self.add(r)
        return self

    def results(self) -> list[dict]:
        out: list[dict] = []
        for c in self.columns:
            name = c.source_name
            exists = self._exists[name]
            if not self._seen_key[name]:
                exists.failed = 1
                exists.samples = []
            out.append(exists.result(passed=self._seen_key[name]))
            if name in self._cast:
                cast = self._cast[name]
                rate = cast.failed / cast.checked if cast.checked else 0.0
                out.append(cast.result(passed=rate <= TYPE_CAST_MAX_FAILURE_RATE))
            if name in self._zeros:
                out.append(self._zeros[name].result(passed=self._zeros[name].failed == 0))
            if name in self._ambiguous:
                amb = self._ambiguous[name]
                out.append(amb.result(passed=not (amb.checked > 0 and amb.failed == amb.checked)))
            if name in self._not_empty:
                self._not_empty[name].checked = self.rows
                out.append(self._not_empty[name].result(passed=self._not_empty[name].failed == 0))

        present = _Counter("id_present", None, checked=1)
        if not self.id_cols:
            present.failed = 1
        out.append(present.result(passed=bool(self.id_cols)))
        if self.id_cols:
            out.append(self._id_not_empty.result(passed=self._id_not_empty.failed == 0))
            out.append(self._id_unique.result(passed=self._id_unique.failed == 0))
        return out


def run_checks(columns: list[Column], rows: Iterable[RawRow]) -> list[dict]:
    return SuggestionChecker(columns).add_all(rows).results()


def decide(checks: list[dict], change_needs_person: bool) -> str:
    """approved / needs_review / rejected, as described for POST /suggestions."""
    failed = {c["check"] for c in checks if not c["passed"]}
    if "column_exists" in failed:
        return "rejected"
    if failed or change_needs_person:
        return "needs_review"
    return "approved"


def data_checks_pass(checks: list[dict]) -> bool:
    """After a person's approval only data checks must pass; judgement checks are accepted."""
    return all(c["passed"] for c in checks if c["check"] in DATA_CHECKS)
