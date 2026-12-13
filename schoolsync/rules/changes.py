"""What changed between the latest saved version and a new design, and whether a person must approve it.

Columns are matched by `source_name`. See `ChangeType` in openapi.yaml.
"""
from __future__ import annotations

from dataclasses import dataclass

from .design import Column, design_key


@dataclass(frozen=True)
class Change:
    change_type: str | None  # None: the design is identical to the latest version
    needs_person: bool
    reasons: tuple[str, ...] = ()


def classify(old: list[Column] | None, new: list[Column]) -> Change:
    if old is None:
        return Change("first_version", False)
    if design_key(old) == design_key(new):
        return Change(None, False)

    old_by = {c.source_name: c for c in old}
    new_by = {c.source_name: c for c in new}
    added = [new_by[n] for n in new_by if n not in old_by]
    removed = [old_by[n] for n in old_by if n not in new_by]
    kept = [n for n in new_by if n in old_by]
    changed = [n for n in kept if old_by[n].design_key() != new_by[n].design_key()]

    renamed: tuple[Column, Column] | None = None
    if not changed and len(added) == 1 and len(removed) == 1:
        a, r = added[0], removed[0]
        if a.meaning == r.meaning and a.type == r.type:
            renamed = (r, a)

    if not added and not removed and changed and all(_only_widened(old_by[n], new_by[n]) for n in changed):
        change_type = "type_widened"
    elif renamed:
        change_type = "column_renamed"
    elif added and not removed and not changed:
        change_type = "column_added"
    elif removed and not added and not changed:
        change_type = "column_removed"
    else:
        change_type = "other"

    reasons: list[str] = []
    if change_type == "other":
        reasons.append("the change is not one of the simple kinds")
    if not renamed:
        for c in removed:
            if not c.can_be_empty:
                reasons.append(f"removes required column {c.source_name!r}")
    if _id_set(old, renamed) != _id_set(new, None):
        reasons.append("the ID columns change")
    return Change(change_type, bool(reasons), tuple(reasons))


def _only_widened(a: Column, b: Column) -> bool:
    """Same column except integer -> decimal."""
    return a.type == "integer" and b.type == "decimal" and \
        a.design_key()[:2] + a.design_key()[3:] == b.design_key()[:2] + b.design_key()[3:]


def _id_set(columns: list[Column], renamed: tuple[Column, Column] | None) -> frozenset[str]:
    """Names of ID columns; a renamed ID column counts under its new name, so a rename keeps the ID."""
    names = {c.source_name for c in columns if c.part_of_id}
    if renamed:
        old, new = renamed
        if old.source_name in names and old.part_of_id == new.part_of_id:
            names = (names - {old.source_name}) | {new.source_name}
    return frozenset(names)
