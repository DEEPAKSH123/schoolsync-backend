from schoolsync.rules.checks import RawRow, data_checks_pass, decide, run_checks
from schoolsync.rules.design import Column


def col(name, meaning, type_="text", empty=False, pid=False, **kw):
    return Column(name, meaning, type_, empty, pid, **kw)


def rows(*dicts):
    return [RawRow("f.csv", i, d) for i, d in enumerate(dicts, 1)]


def by(results, check, column=None):
    return next(r for r in results if r["check"] == check and r["column"] == column)


def test_missing_column_is_rejected():
    res = run_checks([col("Nope", "other", empty=True)], rows({"A": "1"}))
    exists = by(res, "column_exists", "Nope")
    assert not exists["passed"] and exists["checked"] == 1 and exists["failed"] == 1
    assert decide(res, False) == "rejected"


def test_type_cast_allows_one_in_a_thousand():
    data = [{"Id": str(i), "M": "x" if i == 1 else str(i)} for i in range(1000)]
    res = run_checks([col("Id", "student_id", pid=True), col("M", "marks", "integer", empty=True)], rows(*data))
    cast = by(res, "type_cast", "M")
    assert cast["passed"] and cast["failed"] == 1 and cast["checked"] == 1000
    assert cast["sample_rows"] == [{"source_file": "f.csv", "source_row": 2}]


def test_type_cast_fails_above_the_limit():
    data = [{"M": "x" if i < 2 else "1"} for i in range(1000)]
    res = run_checks([col("M", "marks", "integer", empty=True)], rows(*data))
    assert not by(res, "type_cast", "M")["passed"]


def test_type_cast_skips_empty_values():
    res = run_checks([col("M", "marks", "integer", empty=True, empty_values=("AB",))],
                     rows({"M": "AB"}, {"M": " "}, {}, {"M": "5"}))
    cast = by(res, "type_cast", "M")
    assert cast["checked"] == 1 and cast["failed"] == 0


def test_leading_zeros_need_a_person():
    res = run_checks([col("R", "student_id", "integer", pid=True)], rows({"R": "0001"}, {"R": "0002"}))
    zeros = by(res, "leading_zeros", "R")
    assert not zeros["passed"] and zeros["failed"] == 2
    assert decide(res, False) == "needs_review"
    assert data_checks_pass(res)  # a person may accept it


def test_date_ambiguous_only_when_every_value_is():
    c = col("D", "date", "date", format="DD/MM/YYYY")
    assert not by(run_checks([c], rows({"D": "01/02/2026"}, {"D": "03/04/2026"})), "date_ambiguous", "D")["passed"]
    assert by(run_checks([c], rows({"D": "01/02/2026"}, {"D": "13/04/2026"})), "date_ambiguous", "D")["passed"]


def test_not_empty_counts_rows():
    res = run_checks([col("N", "student_name")], rows({"N": "A"}, {"N": ""}, {}))
    ne = by(res, "not_empty", "N")
    assert ne["checked"] == 3 and ne["failed"] == 2 and not ne["passed"]


def test_id_checks():
    res = run_checks([col("A", "class", pid=True), col("B", "section", pid=True)],
                     rows({"A": "1", "B": "x"}, {"A": "1", "B": " x "}, {"A": "1", "B": ""}, {"A": "2", "B": "x"}))
    assert by(res, "id_present")["passed"]
    empty = by(res, "id_not_empty")
    assert empty["failed"] == 1 and empty["checked"] == 4
    unique = by(res, "id_unique")
    assert unique["failed"] == 1 and unique["checked"] == 3
    assert unique["sample_rows"] == [{"source_file": "f.csv", "source_row": 2}]


def test_no_id_column():
    res = run_checks([col("A", "other")], rows({"A": "1"}))
    assert not by(res, "id_present")["passed"]
    assert {r["check"] for r in res} == {"column_exists", "not_empty", "id_present"}
    assert decide(res, False) == "needs_review"
    assert not data_checks_pass(res)


def test_check_order_follows_suggestion_columns():
    res = run_checks([col("B", "marks", "integer", pid=True), col("A", "other", "date", format="DD/MM/YYYY")],
                     rows({"A": "01/01/2026", "B": "1"}))
    assert [(r["check"], r["column"]) for r in res] == [
        ("column_exists", "B"), ("type_cast", "B"), ("leading_zeros", "B"), ("not_empty", "B"),
        ("column_exists", "A"), ("type_cast", "A"), ("date_ambiguous", "A"), ("not_empty", "A"),
        ("id_present", None), ("id_not_empty", None), ("id_unique", None)]


def test_sample_rows_stop_at_ten():
    res = run_checks([col("N", "student_name")], rows(*[{} for _ in range(25)]))
    assert len(by(res, "not_empty", "N")["sample_rows"]) == 10


def test_clean_suggestion_is_approved_unless_the_change_needs_a_person():
    res = run_checks([col("Id", "student_id", pid=True)], rows({"Id": "a"}, {"Id": "b"}))
    assert decide(res, False) == "approved"
    assert decide(res, True) == "needs_review"
