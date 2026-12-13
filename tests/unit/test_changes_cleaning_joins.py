from datetime import date

from schoolsync.rules.changes import classify
from schoolsync.rules.checks import RawRow
from schoolsync.rules.cleaning import RowCleaner
from schoolsync.rules.design import Column, validation_errors
from schoolsync.rules.joins import join_decision, join_kind


def col(name, meaning, type_="text", empty=False, pid=False, **kw):
    return Column(name, meaning, type_, empty, pid, **kw)


BASE = [col("Code", "student_id", pid=True), col("Marks", "marks", "integer")]


# ----------------------------------------------------------------- change types

def test_first_version():
    assert classify(None, BASE).change_type == "first_version"


def test_identical_design_is_no_change_even_with_new_confidence_or_order():
    again = [Column("Marks", "marks", "integer", False, False, confidence=0.1), BASE[0]]
    ch = classify(BASE, again)
    assert ch.change_type is None and not ch.needs_person


def test_column_added():
    ch = classify(BASE, BASE + [col("House", "house", empty=True)])
    assert ch.change_type == "column_added" and not ch.needs_person


def test_adding_an_id_column_needs_a_person():
    ch = classify(BASE, BASE + [col("Sec", "section", pid=True)])
    assert ch.change_type == "column_added" and ch.needs_person


def test_removing_a_required_column_needs_a_person():
    ch = classify(BASE, BASE[:1])
    assert ch.change_type == "column_removed" and ch.needs_person


def test_removing_an_optional_column_is_fine():
    ch = classify(BASE + [col("House", "house", empty=True)], BASE)
    assert ch.change_type == "column_removed" and not ch.needs_person


def test_type_widened():
    ch = classify(BASE, [BASE[0], col("Marks", "marks", "decimal")])
    assert ch.change_type == "type_widened" and not ch.needs_person


def test_narrowing_is_other():
    old = [BASE[0], col("Marks", "marks", "decimal")]
    ch = classify(old, BASE)
    assert ch.change_type == "other" and ch.needs_person


def test_rename_keeps_the_id():
    ch = classify(BASE, [col("Student Code", "student_id", pid=True), BASE[1]])
    assert ch.change_type == "column_renamed" and not ch.needs_person


def test_changing_a_flag_is_other():
    ch = classify(BASE, [BASE[0], col("Marks", "marks", "integer", empty=True)])
    assert ch.change_type == "other" and ch.needs_person


# ----------------------------------------------------------------- validation

def test_validation_errors():
    errs = validation_errors([col("A", "date", "date"), col("A", "date")])
    assert any("format" in e for e in errs)
    assert any("source_name" in e for e in errs)
    assert any("meaning" in e for e in errs)


# ----------------------------------------------------------------- cleaning rows

def test_cleaner_types_values_and_rejects():
    cols = [col("Id", "student_id", pid=True), col("D", "date", "date", format="DD/MM/YYYY"),
            col("M", "marks", "integer", empty=True, empty_values=("AB",))]
    cl = RowCleaner(cols)
    ok, rej = cl.clean(RawRow("f", 1, {"Id": " S1 ", "D": "01/02/2026", "M": "AB"}))
    assert ok == ("S1", date(2026, 2, 1), None) and rej == []
    bad, rej = cl.clean(RawRow("f", 2, {"Id": "", "D": "31/02/2026", "M": "x"}))
    assert bad is None
    assert [(r.column, r.reason) for r in rej] == [("D", "cannot_convert"), ("Id", "empty_not_allowed"),
                                                   ("M", "cannot_convert")]
    dup, rej = cl.clean(RawRow("f", 3, {"Id": "S1", "D": "02/02/2026", "M": "4"}))
    assert dup is None and [(r.column, r.value, r.reason) for r in rej] == [(None, None, "duplicate_id")]


def test_rejected_row_does_not_claim_the_id():
    cl = RowCleaner([col("Id", "student_id", pid=True), col("M", "marks", "integer")])
    assert cl.clean(RawRow("f", 1, {"Id": "A", "M": "x"}))[0] is None
    assert cl.clean(RawRow("f", 2, {"Id": "A", "M": "1"}))[0] == ("A", 1)


# ----------------------------------------------------------------- joins

def test_join_kinds_and_decision():
    assert join_kind(True, True) == "one_to_one"
    assert join_kind(False, True) == "many_to_one"
    assert join_kind(True, False) == "one_to_many"
    assert join_kind(False, False) == "many_to_many"
    assert join_decision(0.95, False) == "safe"
    assert join_decision(0.94, False) == "unsafe"
    assert join_decision(1.0, True) == "unsafe"
