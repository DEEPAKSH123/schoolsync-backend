"""The table design an AI suggests (and a person may correct): plain data, no I/O.

A `Column` maps one key of the raw `row_data` (its `source_name`) to a typed column of the clean table,
named by its `meaning`. A design is an ordered list of columns.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from typing import Any

MEANINGS = (
    "student_id", "student_name", "class", "section", "date_of_birth", "admission_date", "house",
    "class_teacher", "room", "class_strength", "date", "attendance_status", "subject", "exam", "exam_date",
    "marks", "max_marks", "remarks", "other",
)
TYPES = ("text", "integer", "decimal", "date", "boolean")
DATE_FORMATS = ("DD/MM/YYYY", "MM/DD/YYYY", "DD-MM-YYYY", "MM-DD-YYYY", "YYYY-MM-DD", "DD-Mon-YYYY")
NUMERIC_TYPES = ("integer", "decimal")


@dataclass(frozen=True)
class Column:
    source_name: str
    meaning: str
    type: str
    can_be_empty: bool
    part_of_id: bool
    format: str | None = None
    empty_values: tuple[str, ...] = ()
    confidence: float | None = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Column":
        return cls(
            source_name=d["source_name"],
            meaning=d["meaning"],
            type=d["type"],
            can_be_empty=d["can_be_empty"],
            part_of_id=d["part_of_id"],
            format=d.get("format"),
            empty_values=tuple(d.get("empty_values") or ()),
            confidence=d.get("confidence"),
        )

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["empty_values"] = list(self.empty_values)
        if d["format"] is None:
            del d["format"]
        if d["confidence"] is None:
            del d["confidence"]
        return d

    def design_key(self) -> tuple:
        """What makes two columns 'the same design'. Confidence is the AI's opinion, not the design;
        a format only matters for dates."""
        return (self.source_name, self.meaning, self.type, self.can_be_empty, self.part_of_id,
                self.format if self.type == "date" else None, tuple(sorted(set(self.empty_values))))

    def with_changes(self, changes: dict[str, Any]) -> "Column":
        changes = dict(changes)
        if "empty_values" in changes:
            changes["empty_values"] = tuple(changes["empty_values"] or ())
        return replace(self, **changes)


def design_key(columns: list[Column]) -> tuple:
    """Order-independent identity of a design: saving the same design twice must not make a new version."""
    return tuple(sorted(c.design_key() for c in columns))


def id_columns(columns: list[Column]) -> list[Column]:
    return [c for c in columns if c.part_of_id]


def validation_errors(columns: list[Column]) -> list[str]:
    """Problems that make a design invalid (422). Field types are checked by the API schema first."""
    errors: list[str] = []
    seen_sources: set[str] = set()
    seen_meanings: set[str] = set()
    for c in columns:
        if c.meaning not in MEANINGS:
            errors.append(f"column {c.source_name!r}: unknown meaning {c.meaning!r}")
        if c.type not in TYPES:
            errors.append(f"column {c.source_name!r}: unknown type {c.type!r}")
        if c.type == "date" and c.format not in DATE_FORMATS:
            errors.append(f"column {c.source_name!r}: a date column needs a format, one of {', '.join(DATE_FORMATS)}")
        if c.source_name in seen_sources:
            errors.append(f"source_name {c.source_name!r} appears twice")
        if c.meaning in seen_meanings:
            errors.append(f"meaning {c.meaning!r} appears twice")
        seen_sources.add(c.source_name)
        seen_meanings.add(c.meaning)
    return errors
