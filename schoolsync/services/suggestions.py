"""Checking suggestions, approving them and saving versions."""
from __future__ import annotations

import json
import uuid

from psycopg_pool import ConnectionPool

from ..db import repo
from ..rules import changes, checks
from ..rules.design import Column, design_key, validation_errors
from .errors import Conflict, Invalid, NotFound
from .util import is_uuid


def _columns(raw: list[dict]) -> list[Column]:
    return [Column.from_dict(c) for c in raw]


def _key_text(columns: list[Column]) -> str:
    return json.dumps(design_key(columns))


def _run_checks(pool: ConnectionPool, tenant: str, dataset: str, columns: list[Column]) -> list[dict]:
    with pool.connection() as conn, conn.transaction():
        return checks.run_checks(columns, repo.stream_raw_rows(conn, tenant, dataset))


def _result(sid: str, dataset: str, decision: str, version, change_type, check_results) -> dict:
    return {"suggestion_id": sid, "dataset": dataset, "decision": decision, "version": version,
            "change_type": change_type, "checks": check_results}


def _save_version_if(conn, tenant: str, dataset: str, columns: list[Column], sid: str,
                     want_save: bool) -> tuple[int | None, str | None, bool]:
    """Compare with the latest version under the dataset lock; save a new version if asked and allowed.

    Returns (version or None, change_type, needs_person). Caller holds a transaction.
    """
    repo.lock_dataset(conn, tenant, dataset)
    latest = repo.latest_version(conn, tenant, dataset)
    old = _columns(latest["columns"]) if latest else None
    change = changes.classify(old, columns)
    if not want_save:
        return None, change.change_type, change.needs_person
    if change.change_type is None:  # identical to the latest version: reuse it
        return latest["version"], None, False
    version = (latest["version"] if latest else 0) + 1
    repo.insert_version(conn, tenant, dataset, version, change.change_type,
                        [c.to_dict() for c in columns], _key_text(columns), sid)
    return version, change.change_type, change.needs_person


def submit(pool: ConnectionPool, tenant: str, body: dict) -> dict:
    if body.get("tenant_id") not in (None, tenant):
        raise Invalid("tenant_id does not match the tenant in the path")
    dataset = body["dataset"]
    columns = _columns(body["columns"])
    if errors := validation_errors(columns):
        raise Invalid("; ".join(errors), code="invalid_suggestion")

    with pool.connection() as conn:
        if not repo.dataset_exists(conn, tenant, dataset):
            raise NotFound(f"no raw rows for dataset {dataset!r}", code="dataset_not_found")

    check_results = _run_checks(pool, tenant, dataset, columns)
    sid = str(uuid.uuid4())
    with pool.connection() as conn, conn.transaction():
        # First see what the change would be, then decide, then save only if approved.
        _, change_type, needs_person = _save_version_if(conn, tenant, dataset, columns, sid, want_save=False)
        decision = checks.decide(check_results, needs_person)
        version = None
        repo.insert_suggestion(conn, tenant, sid, dataset, [c.to_dict() for c in columns], decision, None,
                               change_type, check_results)
        if decision == "approved":
            version, change_type, _ = _save_version_if(conn, tenant, dataset, columns, sid, want_save=True)
            repo.update_suggestion(conn, tenant, sid, [c.to_dict() for c in columns], decision, version,
                                   change_type, check_results, approved_by=None)
    return _result(sid, dataset, decision, version, change_type, check_results)


def get(pool: ConnectionPool, tenant: str, sid: str) -> dict:
    with pool.connection() as conn:
        s = repo.get_suggestion(conn, tenant, sid) if is_uuid(sid) else None
    if s is None:
        raise NotFound(f"no suggestion {sid!r}")
    return _result(s["suggestion_id"], s["dataset"], s["decision"], s["version"], s["change_type"], s["checks"])


def approve(pool: ConnectionPool, tenant: str, sid: str, body: dict) -> dict:
    with pool.connection() as conn:
        s = repo.get_suggestion(conn, tenant, sid) if is_uuid(sid) else None
    if s is None:
        raise NotFound(f"no suggestion {sid!r}")
    if s["decision"] == "approved":
        raise Conflict("this suggestion is already approved", code="already_approved")

    columns = _merge(_columns(s["columns"]), body.get("columns") or [])
    if errors := validation_errors(columns):
        raise Invalid("; ".join(errors), code="invalid_suggestion")
    dataset = s["dataset"]
    check_results = _run_checks(pool, tenant, dataset, columns)

    with pool.connection() as conn, conn.transaction():
        current = repo.get_suggestion(conn, tenant, sid, for_update=True)
        if current["decision"] == "approved":
            raise Conflict("this suggestion is already approved", code="already_approved")
        if not checks.data_checks_pass(check_results):
            _, change_type, needs_person = _save_version_if(conn, tenant, dataset, columns, sid, want_save=False)
            result = _result(sid, dataset, checks.decide(check_results, needs_person), None, change_type,
                             check_results)
            # Nothing is saved: the suggestion keeps its earlier design and result.
            raise Conflict("data checks still fail; fix the columns and approve again", code="checks_failed",
                           result=result)
        version, change_type, _ = _save_version_if(conn, tenant, dataset, columns, sid, want_save=True)
        repo.update_suggestion(conn, tenant, sid, [c.to_dict() for c in columns], "approved", version,
                               change_type, check_results, approved_by=body.get("approved_by"))
    return _result(sid, dataset, "approved", version, change_type, check_results)


def _merge(columns: list[Column], overrides: list[dict]) -> list[Column]:
    by_name = {c.source_name: c for c in columns}
    for o in overrides:
        name = o["source_name"]
        if name not in by_name:
            raise Invalid(f"column {name!r} is not in the suggestion", code="invalid_approval")
        changes_ = {k: v for k, v in o.items() if k != "source_name" and v is not None}
        by_name[name] = by_name[name].with_changes(changes_)
    return [by_name[c.source_name] for c in columns]

