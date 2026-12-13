import threading

import psycopg

from .conftest import col


# --------------------------------------------------------------------------- keeping school groups apart

def test_unknown_key_is_401(client):
    r = client.get("/v1/tenants/alpha/datasets/x/versions", headers={"X-Api-Key": "nope"})
    assert r.status_code == 401 and r.headers["content-type"].startswith("application/problem+json")


def test_every_route_hides_another_groups_data(alpha, beta, add_rows):
    ds = add_rows("beta", [{"Id": "1"}])
    res = beta.suggest(ds, [col("Id", "student_id", pid=True)])
    job = beta.build(ds, res["version"])
    # alpha's key on beta's paths: 404 everywhere, never 403, never data.
    paths = [("get", f"/datasets/{ds}/versions"), ("get", f"/datasets/{ds}/versions/1"),
             ("get", f"/datasets/{ds}/rows"), ("get", f"/datasets/{ds}/rejected?version=1"),
             ("get", f"/suggestions/{res['suggestion_id']}"), ("get", f"/jobs/{job['job_id']}"),
             ("post", f"/suggestions/{res['suggestion_id']}/approve"), ("post", f"/datasets/{ds}/builds")]
    for method, path in paths:
        r = getattr(alpha.c, method)(f"/v1/tenants/beta{path}", headers={"X-Api-Key": alpha.key},
                                     **({"json": {"version": 1}} if method == "post" else {}))
        assert r.status_code == 404, (path, r.status_code)
    # and beta's ids through alpha's own paths are unknown too
    assert alpha.get(f"/suggestions/{res['suggestion_id']}").status_code == 404
    assert alpha.get(f"/jobs/{job['job_id']}").status_code == 404
    assert alpha.post("/suggestions", {"dataset": ds, "columns": [col("Id", "student_id")]}).status_code == 404


# --------------------------------------------------------------------------- hostile names

HOSTILE = 'x"; DROP TABLE raw_records; --'


def test_hostile_column_names_are_just_data(alpha, add_rows, db_url):
    ds = add_rows("alpha", [{HOSTILE: str(i), "Robert'); DROP TABLE builds;--": "n"} for i in range(5)])
    res = alpha.suggest(ds, [col(HOSTILE, "student_id", pid=True),
                             col("Robert'); DROP TABLE builds;--", "remarks", empty=True)])
    assert res["decision"] == "approved"
    job = alpha.build(ds, res["version"])
    assert job["status"] == "succeeded" and job["rows_loaded"] == 5
    assert [r["student_id"] for r in alpha.rows(ds)] == ["0", "1", "2", "3", "4"]
    with psycopg.connect(db_url) as conn:
        assert conn.execute("SELECT count(*) FROM raw_records").fetchone()[0] > 0
        assert conn.execute("SELECT count(*) FROM builds").fetchone()[0] > 0


def test_hostile_dataset_and_tenant_names_are_refused(alpha, client):
    r = alpha.post("/suggestions", {"dataset": 'a"; drop table raw_records', "columns": [col("A", "other")]})
    assert r.status_code == 422
    r = client.get('/v1/tenants/x";drop/datasets/a/versions', headers={"X-Api-Key": alpha.key})
    assert r.status_code == 404


# --------------------------------------------------------------------------- suggestions

def test_invalid_suggestions_are_422(alpha, add_rows):
    ds = add_rows("alpha", [{"A": "1", "B": "2"}])
    bad = [
        [col("A", "date", "date")],                                    # date without format
        [col("A", "date", "date", format="YYYY/MM/DD")],               # unknown format
        [col("A", "other"), col("A", "remarks")],                      # same source twice
        [col("A", "other"), col("B", "other")],                        # same meaning twice
        [{"source_name": "A", "meaning": "other", "type": "text", "can_be_empty": "yes", "part_of_id": False}],
        [],
    ]
    for columns in bad:
        r = alpha.post("/suggestions", {"dataset": ds, "columns": columns})
        assert r.status_code == 422, columns
        assert r.headers["content-type"].startswith("application/problem+json")
    r = alpha.post("/suggestions", {"tenant_id": "beta", "dataset": ds, "columns": [col("A", "other")]})
    assert r.status_code == 422


def test_approve_flow(alpha, add_rows):
    ds = add_rows("alpha", [{"Id": f"{i:03d}", "M": "AB" if i == 2 else str(i)} for i in range(1, 11)])
    res = alpha.suggest(ds, [col("Id", "student_id", "integer", pid=True), col("M", "marks", "integer")])
    assert res["decision"] == "needs_review" and res["version"] is None
    sid = res["suggestion_id"]
    # unknown column in an override
    assert alpha.post(f"/suggestions/{sid}/approve", {"columns": [{"source_name": "Zzz"}]}).status_code == 422
    # data checks still fail: 409 with the new result, nothing saved
    r = alpha.post(f"/suggestions/{sid}/approve", {"columns": [{"source_name": "Id", "type": "text"}]})
    assert r.status_code == 409 and r.json()["result"]["decision"] == "needs_review"
    assert alpha.get(f"/datasets/{ds}/versions").status_code == 404
    # leading zeros are a judgement call; the empty marker is a data fix
    r = alpha.post(f"/suggestions/{sid}/approve", {"approved_by": "deepak", "columns": [
        {"source_name": "M", "empty_values": ["AB"], "can_be_empty": True}]})
    assert r.status_code == 200 and r.json()["decision"] == "approved" and r.json()["version"] == 1
    assert alpha.get(f"/suggestions/{sid}").json()["version"] == 1
    assert alpha.post(f"/suggestions/{sid}/approve", {}).status_code == 409


def test_missing_column_is_rejected(alpha, add_rows):
    ds = add_rows("alpha", [{"A": "1"}])
    res = alpha.suggest(ds, [col("A", "student_id", pid=True), col("Nope", "other", empty=True)])
    assert res["decision"] == "rejected" and res["version"] is None


def test_versions_are_numbered_and_never_change(alpha, add_rows):
    ds = add_rows("alpha", [{"A": "1", "B": "x"}])
    v1 = alpha.suggest(ds, [col("A", "student_id", pid=True)])
    v2 = alpha.suggest(ds, [col("A", "student_id", pid=True), col("B", "remarks", empty=True)])
    again = alpha.suggest(ds, [col("B", "remarks", empty=True), col("A", "student_id", pid=True)])
    assert (v1["version"], v2["version"], again["version"]) == (1, 2, 2)
    assert again["change_type"] is None
    first = alpha.get(f"/datasets/{ds}/versions/1").json()
    assert [c["source_name"] for c in first["columns"]] == ["A"]


def test_concurrent_approvals_get_distinct_versions(alpha, add_rows):
    ds = add_rows("alpha", [{"A": "01", "B": "2", "C": "3", "D": "4"}])
    # Leading zeros make each one need a person; approving them at once must still number 1, 2, 3.
    sids = [alpha.suggest(ds, [col("A", "student_id", "integer", pid=True), col(x, m, empty=True)])["suggestion_id"]
            for x, m in [("B", "remarks"), ("C", "house"), ("D", "room")]]
    out = []
    threads = [threading.Thread(target=lambda s=s: out.append(alpha.post(f"/suggestions/{s}/approve", {}).json()))
               for s in sids]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(r["version"] for r in out) == [1, 2, 3]


# --------------------------------------------------------------------------- builds and reading

def test_build_counts_and_rejected_listing(alpha, add_rows):
    ds = add_rows("alpha", [{"Id": str(i), "M": str(i)} for i in range(3, 3000)], source_file="a.csv")
    res = alpha.suggest(ds, [col("Id", "student_id", pid=True), col("M", "marks", "integer")])
    assert res["decision"] == "approved"
    # A new file arrives after the design was approved, with problems the build must catch.
    add_rows("alpha", [{"Id": "1", "M": "5"}, {"Id": "2", "M": "x"}, {"Id": "1", "M": "7"}, {"Id": "", "M": "y"}],
             name=ds, source_file="0_late.csv")
    job = alpha.build(ds, res["version"])
    assert (job["rows_received"], job["rows_loaded"], job["rows_rejected"]) == (3001, 2998, 3)
    items = alpha.get(f"/datasets/{ds}/rejected", params={"version": res["version"]}).json()["items"]
    assert [(i["source_row"], i["column"], i["reason"]) for i in items] == [
        (2, "M", "cannot_convert"), (3, None, "duplicate_id"), (4, "Id", "empty_not_allowed"),
        (4, "M", "cannot_convert")]


def test_bad_cursor_is_422(alpha, add_rows):
    ds = add_rows("alpha", [{"A": "1"}])
    v = alpha.suggest(ds, [col("A", "student_id", pid=True)])["version"]
    alpha.build(ds, v)
    assert alpha.get(f"/datasets/{ds}/rows", params={"cursor": "garbage!"}).status_code == 422


def test_readers_never_see_a_half_built_table(alpha, add_rows):
    ds = add_rows("alpha", [{"Id": str(i)} for i in range(20000)])
    v = alpha.suggest(ds, [col("Id", "student_id", pid=True)])["version"]
    alpha.build(ds, v)
    stop, errors = threading.Event(), []

    def read():
        while not stop.is_set():
            r = alpha.get(f"/datasets/{ds}/rows", params={"version": v, "limit": 5})
            if r.status_code != 200 or len(r.json()["rows"]) != 5:
                errors.append(r.status_code)

    readers = [threading.Thread(target=read) for _ in range(3)]
    [t.start() for t in readers]
    for _ in range(3):
        assert alpha.build(ds, v)["rows_loaded"] == 20000
    stop.set()
    [t.join() for t in readers]
    assert errors == []
    assert len(alpha.rows(ds, version=v)) == 20000


# --------------------------------------------------------------------------- joins

def test_join_errors(alpha, add_rows):
    a = add_rows("alpha", [{"Id": "1", "N": "5"}])
    v = alpha.suggest(a, [col("Id", "student_id", pid=True), col("N", "marks", "integer")])["version"]
    alpha.build(a, v)
    r = alpha.post("/joins/check", {"left": {"dataset": a, "column": "marks"}, "right": {"dataset": a, "column": "student_id"}})
    assert r.status_code == 422  # integer vs text
    r = alpha.post("/joins/check", {"left": {"dataset": a, "column": "house"}, "right": {"dataset": a, "column": "house"}})
    assert r.status_code == 422  # not in that version
    b = add_rows("alpha", [{"Id": "1"}])
    alpha.suggest(b, [col("Id", "student_id", pid=True)])
    r = alpha.post("/joins/check", {"left": {"dataset": a, "column": "student_id"}, "right": {"dataset": b, "column": "student_id"}})
    assert r.status_code == 409  # b never built


def test_join_empty_values_never_match(alpha, add_rows):
    left = add_rows("alpha", [{"K": "1", "S": "a"}, {"K": "2", "S": ""}, {"K": "3", "S": "b"}])
    right = add_rows("alpha", [{"S": "a"}, {"S": "c"}])
    lv = alpha.suggest(left, [col("K", "student_id", pid=True), col("S", "subject", empty=True)])["version"]
    rv = alpha.suggest(right, [col("S", "subject", pid=True)])["version"]
    alpha.build(left, lv), alpha.build(right, rv)
    body = alpha.post("/joins/check", {"left": {"dataset": left, "column": "subject"},
                                       "right": {"dataset": right, "column": "subject"}}).json()
    assert body["left_rows"] == 3 and body["match_rate"] == 0.5 and body["kind"] == "one_to_one"
    assert body["decision"] == "unsafe"


# --------------------------------------------------------------------------- activation (bonus)

def test_activate_switches_checks_totals_and_rolls_back(alpha, add_rows):
    rows = [{"Id": str(i), "M": "7.5" if i == 1 else str(i), "M2": str(i * 2)} for i in range(1, 1001)]
    ds = add_rows("alpha", rows)
    ident = col("Id", "student_id", pid=True)
    v1 = alpha.suggest(ds, [ident, col("M", "marks", "integer")])["version"]  # 1 in 1000 fails: allowed
    v2 = alpha.suggest(ds, [ident, col("M", "marks", "decimal")])["version"]  # loads that row too
    v3 = alpha.suggest(ds, [ident, col("M2", "marks", "decimal")])["version"]  # marks from another column
    assert (v1, v2, v3) == (1, 2, 3)

    assert alpha.post(f"/datasets/{ds}/versions/{v1}/activate").json() == {"dataset": ds, "active_version": v1}
    assert alpha.post(f"/datasets/{ds}/versions/{v1}/activate").status_code == 200  # no-op
    # v2 loses no row and the totals over shared rows are equal: allowed
    assert alpha.post(f"/datasets/{ds}/versions/{v2}/activate").status_code == 200
    assert alpha.get(f"/datasets/{ds}/rows").json()["version"] == v2
    # v3 would change the marks total: refused, v2 stays active
    r = alpha.post(f"/datasets/{ds}/versions/{v3}/activate")
    assert r.status_code == 409 and "marks" in r.json()["detail"]
    assert alpha.get(f"/datasets/{ds}/rows").json()["version"] == v2

    assert alpha.post(f"/datasets/{ds}/versions/{v1}/rollback").status_code == 409  # not the active one
    r = alpha.post(f"/datasets/{ds}/versions/{v2}/rollback")
    assert r.status_code == 200 and r.json()["active_version"] == v1
    assert alpha.get(f"/datasets/{ds}/rows").json()["version"] == v1
    assert alpha.post(f"/datasets/{ds}/versions/{v1}/rollback").status_code == 409  # nothing before v1


def test_activate_refuses_a_version_that_drops_rows(alpha, add_rows):
    ds = add_rows("alpha", [{"Id": str(i), "D": "bad" if i == 5 else "01/01/2026"} for i in range(1, 1001)])
    v1 = alpha.suggest(ds, [col("Id", "student_id", pid=True)])["version"]
    v2 = alpha.suggest(ds, [col("Id", "student_id", pid=True),
                            col("D", "date", "date", format="YYYY-MM-DD", empty=True)])
    assert v2["decision"] == "needs_review"  # every date fails with this format
    v2 = alpha.suggest(ds, [col("Id", "student_id", pid=True),
                            col("D", "date", "date", format="DD/MM/YYYY", empty=True)])
    assert v2["decision"] == "needs_review"  # 01/01 reads both ways: a person decides
    v2 = alpha.post(f"/suggestions/{v2['suggestion_id']}/approve", {}).json()["version"]
    assert alpha.post(f"/datasets/{ds}/versions/{v1}/activate").status_code == 200
    r = alpha.post(f"/datasets/{ds}/versions/{v2}/activate")
    assert r.status_code == 409 and "1 rows" in r.json()["detail"]
    assert alpha.post(f"/datasets/{ds}/versions/99/activate").status_code == 404
