"""Bonus: switching the version readers see, without downtime, and rolling back.

Readers that don't name a version read the "current" row of dataset_activations. Switching is one
transaction that flips which row is current, so every read sees either the old version or the new one,
never a mix. A version is only activated if it would not lose rows or change totals.
"""
from __future__ import annotations

from psycopg_pool import ConnectionPool

from ..db import repo
from .builds import BuildRunner
from .errors import Conflict, NotFound

NUMERIC = ("integer", "decimal")


def activate(pool: ConnectionPool, runner: BuildRunner, tenant: str, dataset: str, version: int) -> dict:
    with pool.connection() as conn:
        if repo.get_version(conn, tenant, dataset, version) is None:
            raise NotFound(f"dataset {dataset!r} has no version {version}", code="version_not_found")
        current = repo.current_activation(conn, tenant, dataset)
        if current and current["version"] == version:
            return {"dataset": dataset, "active_version": version}
        new_build = repo.current_build(conn, tenant, dataset, version)

    if new_build is None:  # build it now; the old version keeps serving meanwhile
        job = runner.run_now(tenant, dataset, version)
        if job["status"] != "succeeded":
            raise Conflict(f"build of version {version} failed: {job['error']}", code="build_failed")

    with pool.connection() as conn, conn.transaction():
        repo.lock_dataset(conn, tenant, dataset)
        current = repo.current_activation(conn, tenant, dataset, for_update=True)
        if current and current["version"] == version:
            return {"dataset": dataset, "active_version": version}
        new_build = repo.current_build(conn, tenant, dataset, version)
        if current:
            old_build = repo.current_build(conn, tenant, dataset, current["version"])
            _check_safe(conn, old_build, new_build)
        repo.activate_version(conn, tenant, dataset, version, current["id"] if current else None)
    return {"dataset": dataset, "active_version": version}


def _check_safe(conn, old_build: dict | None, new_build: dict) -> None:
    if old_build is None:
        return
    lost = repo.rows_lost(conn, old_build["table"], new_build["table"])
    if lost:
        raise Conflict(f"{lost} rows that the active version loads would be rejected", code="activation_refused")
    old_types = {c["meaning"]: c["type"] for c in old_build["columns"]}
    shared = [c["meaning"] for c in new_build["columns"]
              if c["type"] in NUMERIC and old_types.get(c["meaning"]) in NUMERIC]
    for meaning, old_sum, new_sum in repo.compare_sums(conn, old_build["table"], new_build["table"], shared):
        if old_sum != new_sum:
            raise Conflict(f"total of {meaning!r} would change from {old_sum} to {new_sum}",
                           code="activation_refused")


def rollback(pool: ConnectionPool, tenant: str, dataset: str, version: int) -> dict:
    with pool.connection() as conn, conn.transaction():
        if repo.get_version(conn, tenant, dataset, version) is None:
            raise NotFound(f"dataset {dataset!r} has no version {version}", code="version_not_found")
        repo.lock_dataset(conn, tenant, dataset)
        current = repo.current_activation(conn, tenant, dataset, for_update=True)
        if current is None or current["version"] != version:
            raise Conflict(f"version {version} is not the active version", code="not_active")
        if current["previous_id"] is None:
            raise Conflict("there is no earlier active version to go back to", code="nothing_to_roll_back")
        previous = repo.get_activation(conn, tenant, current["previous_id"])
        repo.make_current(conn, tenant, dataset, previous["id"])
    return {"dataset": dataset, "active_version": previous["version"]}
