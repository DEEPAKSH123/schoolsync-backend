"""All SQL lives here. Every function takes the tenant first and filters by it: that is how one school
group can never read another's rows, even if a route forgets to check.

Identifiers (table and column names) are never built from request text. Clean tables are named from a
server-generated UUID and their columns from the fixed list of meanings, and even those go through
`psycopg.sql.Identifier`, so they are always quoted. Values always go as query parameters.
"""
from __future__ import annotations

import uuid
from typing import Any, Iterator

from psycopg import Connection, sql
from psycopg.types.json import Jsonb

from ..rules.checks import RawRow

CLEAN_SCHEMA = "clean"
SQL_TYPES = {"text": "TEXT", "integer": "BIGINT", "decimal": "NUMERIC", "date": "DATE", "boolean": "BOOLEAN"}


# --------------------------------------------------------------------------- raw rows

def dataset_exists(conn: Connection, tenant: str, dataset: str) -> bool:
    return conn.execute("SELECT EXISTS (SELECT 1 FROM raw_records WHERE tenant_id = %s AND dataset = %s)",
                        (tenant, dataset)).fetchone()[0]


def stream_raw_rows(conn: Connection, tenant: str, dataset: str, batch: int = 5000) -> Iterator[RawRow]:
    """Rows in (source_file, source_row) order through a server-side cursor, so memory stays flat.
    Must be called inside a transaction on `conn`."""
    with conn.cursor(name=f"raw_{uuid.uuid4().hex}") as cur:
        cur.itersize = batch
        cur.execute("SELECT source_file, source_row, row_data FROM raw_records "
                    "WHERE tenant_id = %s AND dataset = %s ORDER BY source_file, source_row, id",
                    (tenant, dataset))
        for source_file, source_row, data in cur:
            yield RawRow(source_file, source_row, data if isinstance(data, dict) else {})


# --------------------------------------------------------------------------- suggestions

def insert_suggestion(conn: Connection, tenant: str, sid: str, dataset: str, columns: list[dict],
                      decision: str, version: int | None, change_type: str | None, checks: list[dict]) -> None:
    conn.execute(
        "INSERT INTO suggestions (id, tenant_id, dataset, columns, decision, version, change_type, checks) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (sid, tenant, dataset, Jsonb(columns), decision, version, change_type, Jsonb(checks)))


def get_suggestion(conn: Connection, tenant: str, sid: str, for_update: bool = False) -> dict | None:
    q = ("SELECT id::text, dataset, columns, decision, version, change_type, checks FROM suggestions "
         "WHERE tenant_id = %s AND id = %s")
    row = conn.execute(q + (" FOR UPDATE" if for_update else ""), (tenant, sid)).fetchone()
    if row is None:
        return None
    keys = ("suggestion_id", "dataset", "columns", "decision", "version", "change_type", "checks")
    return dict(zip(keys, row))


def update_suggestion(conn: Connection, tenant: str, sid: str, columns: list[dict], decision: str,
                      version: int | None, change_type: str | None, checks: list[dict],
                      approved_by: str | None) -> None:
    conn.execute(
        "UPDATE suggestions SET columns = %s, decision = %s, version = %s, change_type = %s, checks = %s, "
        "approved_by = %s, approved_at = CASE WHEN %s = 'approved' THEN now() END "
        "WHERE tenant_id = %s AND id = %s",
        (Jsonb(columns), decision, version, change_type, Jsonb(checks), approved_by, decision, tenant, sid))


# --------------------------------------------------------------------------- versions

def lock_dataset(conn: Connection, tenant: str, dataset: str) -> None:
    """Serialise version numbering for one dataset until the transaction ends."""
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"{tenant}/{dataset}",))


def latest_version(conn: Connection, tenant: str, dataset: str) -> dict | None:
    row = conn.execute("SELECT version, columns, design_key FROM dataset_versions "
                       "WHERE tenant_id = %s AND dataset = %s ORDER BY version DESC LIMIT 1",
                       (tenant, dataset)).fetchone()
    return None if row is None else {"version": row[0], "columns": row[1], "design_key": row[2]}


def insert_version(conn: Connection, tenant: str, dataset: str, version: int, change_type: str,
                   columns: list[dict], design_key: str, suggestion_id: str) -> None:
    conn.execute("INSERT INTO dataset_versions (tenant_id, dataset, version, change_type, columns, design_key, "
                 "suggestion_id) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                 (tenant, dataset, version, change_type, Jsonb(columns), design_key, suggestion_id))


def list_versions(conn: Connection, tenant: str, dataset: str) -> list[dict]:
    rows = conn.execute("SELECT version, change_type, created_at FROM dataset_versions "
                        "WHERE tenant_id = %s AND dataset = %s ORDER BY version", (tenant, dataset)).fetchall()
    return [{"version": v, "change_type": ct, "created_at": ca.isoformat()} for v, ct, ca in rows]


def get_version(conn: Connection, tenant: str, dataset: str, version: int) -> dict | None:
    row = conn.execute("SELECT version, change_type, columns, created_at, current_build_id::text "
                       "FROM dataset_versions WHERE tenant_id = %s AND dataset = %s AND version = %s",
                       (tenant, dataset, version)).fetchone()
    if row is None:
        return None
    return {"dataset": dataset, "version": row[0], "change_type": row[1], "columns": row[2],
            "created_at": row[3].isoformat(), "current_build_id": row[4]}


def default_read_version(conn: Connection, tenant: str, dataset: str) -> int | None:
    """The active version if one was activated, else the highest version with a completed build."""
    row = conn.execute("SELECT version FROM dataset_activations WHERE tenant_id = %s AND dataset = %s "
                       "AND is_current", (tenant, dataset)).fetchone()
    if row:
        return row[0]
    row = conn.execute("SELECT max(version) FROM dataset_versions WHERE tenant_id = %s AND dataset = %s "
                       "AND current_build_id IS NOT NULL", (tenant, dataset)).fetchone()
    return row[0]


# --------------------------------------------------------------------------- builds

def create_build(conn: Connection, tenant: str, dataset: str, version: int) -> str:
    build_id = uuid.uuid4()
    conn.execute("INSERT INTO builds (id, tenant_id, dataset, version, status, table_name) "
                 "VALUES (%s, %s, %s, %s, 'queued', %s)",
                 (build_id, tenant, dataset, version, f"b_{build_id.hex}"))
    return str(build_id)


def get_build(conn: Connection, tenant: str, build_id: str) -> dict | None:
    row = conn.execute("SELECT id::text, dataset, version, status, rows_received, rows_loaded, rows_rejected, "
                       "error, table_name FROM builds WHERE tenant_id = %s AND id = %s",
                       (tenant, build_id)).fetchone()
    if row is None:
        return None
    keys = ("job_id", "dataset", "version", "status", "rows_received", "rows_loaded", "rows_rejected", "error",
            "table_name")
    return dict(zip(keys, row))


def set_build_status(conn: Connection, build_id: str, status: str, error: str | None = None) -> None:
    conn.execute("UPDATE builds SET status = %s, error = %s, "
                 "started_at = CASE WHEN %s = 'running' THEN clock_timestamp() ELSE started_at END, "
                 "finished_at = CASE WHEN %s IN ('succeeded', 'failed') THEN clock_timestamp() END WHERE id = %s",
                 (status, error, status, status, build_id))


def fail_unfinished_builds(conn: Connection) -> int:
    """On start-up: builds that were running when the process stopped will never finish."""
    cur = conn.execute("UPDATE builds SET status = 'failed', error = 'service restarted during the build', "
                       "finished_at = now() WHERE status IN ('queued', 'running')")
    return cur.rowcount


def create_clean_table(conn: Connection, table: str, columns: list[dict]) -> None:
    cols = [sql.SQL("{} {}").format(sql.Identifier(c["meaning"]), sql.SQL(SQL_TYPES[c["type"]])) for c in columns]
    conn.execute(sql.SQL("CREATE TABLE {} (_seq BIGINT NOT NULL, source_file TEXT NOT NULL, "
                         "source_row INTEGER NOT NULL{}{})").format(
        sql.Identifier(CLEAN_SCHEMA, table), sql.SQL(", ") if cols else sql.SQL(""), sql.SQL(", ").join(cols)))


def copy_clean_rows(conn: Connection, table: str, columns: list[dict]):
    names = [sql.Identifier("_seq"), sql.Identifier("source_file"), sql.Identifier("source_row")]
    names += [sql.Identifier(c["meaning"]) for c in columns]
    return conn.cursor().copy(sql.SQL("COPY {} ({}) FROM STDIN").format(
        sql.Identifier(CLEAN_SCHEMA, table), sql.SQL(", ").join(names)))


def index_clean_table(conn: Connection, table: str) -> None:
    conn.execute(sql.SQL("ALTER TABLE {} ADD PRIMARY KEY (_seq)").format(sql.Identifier(CLEAN_SCHEMA, table)))
    conn.execute(sql.SQL("CREATE UNIQUE INDEX ON {} (source_file, source_row)").format(
        sql.Identifier(CLEAN_SCHEMA, table)))
    conn.execute(sql.SQL("ANALYZE {}").format(sql.Identifier(CLEAN_SCHEMA, table)))


def copy_rejected(conn: Connection):
    return conn.cursor().copy("COPY rejected_values (build_id, seq, source_file, source_row, column_name, value, "
                              "reason) FROM STDIN")


def swap_in_build(conn: Connection, tenant: str, dataset: str, version: int, build_id: str,
                  counts: tuple[int, int, int]) -> str | None:
    """Point the version at its new build and mark the build done, in the caller's transaction.
    Returns the previous build's table so it can be dropped after commit."""
    old = conn.execute("SELECT b.table_name, b.id::text FROM dataset_versions v JOIN builds b "
                       "ON b.id = v.current_build_id WHERE v.tenant_id = %s AND v.dataset = %s AND v.version = %s "
                       "FOR UPDATE OF v", (tenant, dataset, version)).fetchone()
    conn.execute("UPDATE dataset_versions SET current_build_id = %s "
                 "WHERE tenant_id = %s AND dataset = %s AND version = %s", (build_id, tenant, dataset, version))
    conn.execute("UPDATE builds SET status = 'succeeded', rows_received = %s, rows_loaded = %s, rows_rejected = %s, "
                 "finished_at = clock_timestamp() WHERE id = %s", (*counts, build_id))
    if old:
        conn.execute("DELETE FROM rejected_values WHERE build_id = %s", (old[1],))
        return old[0]
    return None


def drop_clean_table(conn: Connection, table: str) -> None:
    conn.execute(sql.SQL("DROP TABLE IF EXISTS {}").format(sql.Identifier(CLEAN_SCHEMA, table)))


# --------------------------------------------------------------------------- reading clean tables

def current_build(conn: Connection, tenant: str, dataset: str, version: int) -> dict | None:
    """The completed build readers see for a version, with its column list, or None if never built."""
    row = conn.execute("SELECT b.id::text, b.table_name, v.columns FROM dataset_versions v "
                       "JOIN builds b ON b.id = v.current_build_id "
                       "WHERE v.tenant_id = %s AND v.dataset = %s AND v.version = %s",
                       (tenant, dataset, version)).fetchone()
    return None if row is None else {"build_id": row[0], "table": row[1], "columns": row[2]}


def read_clean_rows(conn: Connection, table: str, columns: list[dict], after_seq: int, limit: int) -> list[tuple]:
    names = [sql.Identifier("_seq"), sql.Identifier("source_file"), sql.Identifier("source_row")]
    names += [sql.Identifier(c["meaning"]) for c in columns]
    q = sql.SQL("SELECT {} FROM {} WHERE _seq > %s ORDER BY _seq LIMIT %s").format(
        sql.SQL(", ").join(names), sql.Identifier(CLEAN_SCHEMA, table))
    return conn.execute(q, (after_seq, limit)).fetchall()


def read_rejected(conn: Connection, build_id: str, after_seq: int, limit: int) -> list[tuple]:
    return conn.execute("SELECT seq, source_file, source_row, column_name, value, reason FROM rejected_values "
                        "WHERE build_id = %s AND seq > %s ORDER BY seq LIMIT %s",
                        (build_id, after_seq, limit)).fetchall()


def join_stats(conn: Connection, left_table: str, left_col: str, right_table: str, right_col: str) -> dict[str, Any]:
    """Counts for a join check, computed in one pass in the database. NULL (empty) values never match."""
    q = sql.SQL("""
        WITH l AS (SELECT {lc} AS k FROM {lt}),
             r AS (SELECT {rc} AS k FROM {rt}),
             r_counts AS (SELECT k, count(*) AS n FROM r WHERE k IS NOT NULL GROUP BY k)
        SELECT
            (SELECT count(*) FROM l),
            (SELECT count(*) FROM r),
            (SELECT count(k) = count(DISTINCT k) FROM l),
            (SELECT coalesce(max(n), 0) <= 1 FROM r_counts),
            (SELECT count(k) FROM l),
            (SELECT count(*) FROM l JOIN r_counts USING (k)),
            (SELECT EXISTS (SELECT 1 FROM l JOIN r_counts USING (k) WHERE r_counts.n > 1))
    """).format(lc=sql.Identifier(left_col), lt=sql.Identifier(CLEAN_SCHEMA, left_table),
                rc=sql.Identifier(right_col), rt=sql.Identifier(CLEAN_SCHEMA, right_table))
    row = conn.execute(q).fetchone()
    keys = ("left_rows", "right_rows", "left_unique", "right_unique", "left_with_value", "left_matched",
            "double_counts")
    return dict(zip(keys, row))


# --------------------------------------------------------------------------- activation (bonus)

def current_activation(conn: Connection, tenant: str, dataset: str, for_update: bool = False) -> dict | None:
    q = ("SELECT id, version, previous_id FROM dataset_activations WHERE tenant_id = %s AND dataset = %s "
         "AND is_current")
    row = conn.execute(q + (" FOR UPDATE" if for_update else ""), (tenant, dataset)).fetchone()
    return None if row is None else {"id": row[0], "version": row[1], "previous_id": row[2]}


def get_activation(conn: Connection, tenant: str, activation_id: int) -> dict | None:
    row = conn.execute("SELECT id, version, previous_id FROM dataset_activations WHERE tenant_id = %s AND id = %s",
                       (tenant, activation_id)).fetchone()
    return None if row is None else {"id": row[0], "version": row[1], "previous_id": row[2]}


def activate_version(conn: Connection, tenant: str, dataset: str, version: int, previous_id: int | None) -> None:
    """One transaction: the old row stops being current and the new one becomes current."""
    conn.execute("UPDATE dataset_activations SET is_current = false WHERE tenant_id = %s AND dataset = %s "
                 "AND is_current", (tenant, dataset))
    conn.execute("INSERT INTO dataset_activations (tenant_id, dataset, version, previous_id) "
                 "VALUES (%s, %s, %s, %s)", (tenant, dataset, version, previous_id))


def make_current(conn: Connection, tenant: str, dataset: str, activation_id: int) -> None:
    conn.execute("UPDATE dataset_activations SET is_current = false WHERE tenant_id = %s AND dataset = %s "
                 "AND is_current", (tenant, dataset))
    conn.execute("UPDATE dataset_activations SET is_current = true WHERE tenant_id = %s AND id = %s",
                 (tenant, activation_id))


def rows_lost(conn: Connection, old_table: str, new_table: str) -> int:
    """Rows the old build loaded that the new build does not."""
    q = sql.SQL("SELECT count(*) FROM {} o WHERE NOT EXISTS (SELECT 1 FROM {} n "
                "WHERE n.source_file = o.source_file AND n.source_row = o.source_row)").format(
        sql.Identifier(CLEAN_SCHEMA, old_table), sql.Identifier(CLEAN_SCHEMA, new_table))
    return conn.execute(q).fetchone()[0]


def compare_sums(conn: Connection, old_table: str, new_table: str, meanings: list[str]) -> list[tuple]:
    """(meaning, old sum, new sum) over rows both builds loaded."""
    if not meanings:
        return []
    parts = []
    for m in meanings:
        parts.append(sql.SQL("sum(o.{m}), sum(n.{m})").format(m=sql.Identifier(m)))
    q = sql.SQL("SELECT {} FROM {} o JOIN {} n USING (source_file, source_row)").format(
        sql.SQL(", ").join(parts), sql.Identifier(CLEAN_SCHEMA, old_table), sql.Identifier(CLEAN_SCHEMA, new_table))
    row = conn.execute(q).fetchone()
    return [(m, row[2 * i], row[2 * i + 1]) for i, m in enumerate(meanings)]
