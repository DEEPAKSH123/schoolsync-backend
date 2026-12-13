"""Reading clean tables: rows, rejected values and join checks."""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any, Callable, TypeVar

from psycopg import errors as pg_errors
from psycopg_pool import ConnectionPool

from ..db import repo
from ..rules.joins import join_decision, join_kind
from .errors import Conflict, Invalid, NotFound
from .util import decode_cursor, encode_cursor

T = TypeVar("T")


def _json_value(v: Any) -> Any:
    if isinstance(v, Decimal):
        return int(v) if v == v.to_integral_value() and v.as_tuple().exponent >= 0 else float(v)
    if isinstance(v, date):
        return v.isoformat()
    return v


def _resolve(conn, tenant: str, dataset: str, version: int | None) -> tuple[int, dict]:
    """Which version and build to read. 404 if the dataset/version is unknown, 409 if never built."""
    if version is None:
        version = repo.default_read_version(conn, tenant, dataset)
        if version is None:
            if not repo.list_versions(conn, tenant, dataset):
                raise NotFound(f"dataset {dataset!r} has no saved versions", code="dataset_not_found")
            raise Conflict(f"dataset {dataset!r} has no completed build yet", code="not_built")
    if repo.get_version(conn, tenant, dataset, version) is None:
        raise NotFound(f"dataset {dataset!r} has no version {version}", code="version_not_found")
    build = repo.current_build(conn, tenant, dataset, version)
    if build is None:
        raise Conflict(f"version {version} of {dataset!r} has no completed build", code="not_built")
    return version, build


def _with_retry(pool: ConnectionPool, fn: Callable[..., T]) -> T:
    """A rebuild may drop the table we just looked up; if so, look again once and read the new one."""
    for attempt in (1, 2):
        try:
            with pool.connection() as conn:
                return fn(conn)
        except pg_errors.UndefinedTable:
            if attempt == 2:
                raise
    raise AssertionError("unreachable")


def _page_start(version: int | None, cursor: str | None) -> tuple[int | None, int]:
    cursor_version, after = decode_cursor(cursor)
    if cursor_version is not None and version is not None and cursor_version != version:
        raise Invalid("this cursor belongs to another version", code="invalid_cursor")
    return (version if version is not None else cursor_version), after


def rows(pool: ConnectionPool, tenant: str, dataset: str, version: int | None, limit: int,
         cursor: str | None) -> dict:
    version, after = _page_start(version, cursor)

    def read(conn):
        v, build = _resolve(conn, tenant, dataset, version)
        cols = build["columns"]
        got = repo.read_clean_rows(conn, build["table"], cols, after, limit + 1)
        return v, cols, got

    v, cols, got = _with_retry(pool, read)
    page = got[:limit]
    names = [c["meaning"] for c in cols]
    out = [{"source_file": r[1], "source_row": r[2], **{n: _json_value(x) for n, x in zip(names, r[3:])}}
           for r in page]
    nxt = encode_cursor(v, page[-1][0]) if len(got) > limit else None
    return {"dataset": dataset, "version": v, "rows": out, "next_cursor": nxt}


def rejected(pool: ConnectionPool, tenant: str, dataset: str, version: int, limit: int, cursor: str | None) -> dict:
    version, after = _page_start(version, cursor)
    with pool.connection() as conn:
        v, build = _resolve(conn, tenant, dataset, version)
        got = repo.read_rejected(conn, build["build_id"], after, limit + 1)
    page = got[:limit]
    items = [{"source_file": f, "source_row": r, "column": c, "value": val, "reason": reason}
             for _, f, r, c, val, reason in page]
    nxt = encode_cursor(v, page[-1][0]) if len(got) > limit else None
    return {"dataset": dataset, "version": v, "items": items, "next_cursor": nxt}


def join_check(pool: ConnectionPool, tenant: str, left: dict, right: dict) -> dict:
    def read(conn):
        sides = []
        for side in (left, right):
            _, build = _resolve(conn, tenant, side["dataset"], side.get("version"))
            col = next((c for c in build["columns"] if c["meaning"] == side["column"]), None)
            if col is None:
                raise Invalid(f"{side['dataset']!r} has no column {side['column']!r} in that version",
                              code="unknown_column")
            sides.append((build["table"], col))
        (lt, lc), (rt, rc) = sides
        if lc["type"] != rc["type"]:
            raise Invalid(f"cannot compare {lc['type']} with {rc['type']}", code="type_mismatch")
        return repo.join_stats(conn, lt, lc["meaning"], rt, rc["meaning"])

    s = _with_retry(pool, read)
    match_rate = s["left_matched"] / s["left_with_value"] if s["left_with_value"] else 0.0
    return {
        "left_rows": s["left_rows"],
        "right_rows": s["right_rows"],
        "left_unique": s["left_unique"],
        "right_unique": s["right_unique"],
        "match_rate": match_rate,
        "kind": join_kind(s["left_unique"], s["right_unique"]),
        "double_counts": s["double_counts"],
        "decision": join_decision(match_rate, s["double_counts"]),
    }
