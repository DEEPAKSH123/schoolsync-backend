"""Turning raw rows into clean typed rows for a saved version. Pure: the build service streams rows
through `RowCleaner` and writes what comes out.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from . import casting
from .casting import CannotConvert
from .checks import RawRow
from .design import Column

CANNOT_CONVERT = "cannot_convert"
EMPTY_NOT_ALLOWED = "empty_not_allowed"
DUPLICATE_ID = "duplicate_id"


@dataclass(frozen=True)
class Rejection:
    source_file: str
    source_row: int
    column: str | None
    value: str | None
    reason: str


class RowCleaner:
    """Feed rows in (source_file, source_row) order. Each call returns (typed values or None, rejections).

    A row is rejected when any value can't convert, or a required/ID value is empty (every such value is
    reported). Among the rows left, a row whose ID repeats an earlier row's ID is rejected once as
    `duplicate_id`, so the earliest row keeps the ID. IDs are compared on their typed values, so '7' and
    '07' in an integer ID column count as the same student.
    """

    def __init__(self, columns: list[Column]):
        self.columns = columns
        self._id_idx = [i for i, c in enumerate(columns) if c.part_of_id]
        self._seen: set[tuple] = set()

    def clean(self, row: RawRow) -> tuple[tuple | None, list[Rejection]]:
        values: list[Any] = []
        problems: list[Rejection] = []
        for c in self.columns:
            text = casting.as_text(row.data.get(c.source_name))
            if casting.is_empty(text, c):
                if not c.can_be_empty or c.part_of_id:
                    problems.append(Rejection(row.source_file, row.source_row, c.source_name, text, EMPTY_NOT_ALLOWED))
                values.append(None)
                continue
            try:
                values.append(casting.convert(text, c))
            except CannotConvert:
                problems.append(Rejection(row.source_file, row.source_row, c.source_name, text, CANNOT_CONVERT))
                values.append(None)
        if problems:
            problems.sort(key=lambda p: p.column or "")
            return None, problems
        if self._id_idx:
            ident = tuple(values[i] for i in self._id_idx)
            if ident in self._seen:
                return None, [Rejection(row.source_file, row.source_row, None, None, DUPLICATE_ID)]
            self._seen.add(ident)
        return tuple(values), []
