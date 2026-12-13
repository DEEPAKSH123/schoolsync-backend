"""Building clean tables in the background.

A build streams the raw rows once, cleans each with `RowCleaner`, and COPYs good rows into a brand new
table `clean.b_<build id>` and bad values into `rejected_values`. All of that, plus pointing the version
at the new table, happens in ONE transaction: until it commits, readers keep seeing the previous build
(or get 409 not_built), so a half-built table is never visible and a rebuild never duplicates rows.
"""
from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor

from psycopg_pool import ConnectionPool

from ..db import repo
from ..rules.cleaning import RowCleaner
from ..rules.design import Column
from .errors import NotFound
from .util import is_uuid

log = logging.getLogger("schoolsync.builds")


class BuildRunner:
    def __init__(self, pool: ConnectionPool, workers: int = 2):
        self.pool = pool
        self.executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="build")

    def shutdown(self) -> None:
        self.executor.shutdown(wait=False, cancel_futures=True)

    def start(self, tenant: str, dataset: str, version: int) -> str:
        with self.pool.connection() as conn:
            if repo.get_version(conn, tenant, dataset, version) is None:
                raise NotFound(f"dataset {dataset!r} has no version {version}", code="version_not_found")
            build_id = repo.create_build(conn, tenant, dataset, version)
        self.executor.submit(self._run_logged, tenant, dataset, version, build_id)
        return build_id

    def run_now(self, tenant: str, dataset: str, version: int) -> dict:
        """Build in the calling thread (used by activation, which needs the result before switching)."""
        with self.pool.connection() as conn:
            build_id = repo.create_build(conn, tenant, dataset, version)
        self._run_logged(tenant, dataset, version, build_id)
        with self.pool.connection() as conn:
            return repo.get_build(conn, tenant, build_id)

    def _run_logged(self, tenant: str, dataset: str, version: int, build_id: str) -> None:
        try:
            run_build(self.pool, tenant, dataset, version, build_id)
        except Exception as exc:  # the job records the failure; the service keeps running
            log.exception("build failed", extra={"tenant": tenant, "build_id": build_id})
            with self.pool.connection() as conn:
                repo.set_build_status(conn, build_id, "failed", error=f"{type(exc).__name__}: {exc}")


def run_build(pool: ConnectionPool, tenant: str, dataset: str, version: int, build_id: str) -> tuple[int, int, int]:
    with pool.connection() as conn:
        repo.set_build_status(conn, build_id, "running")
        detail = repo.get_version(conn, tenant, dataset, version)
        table = repo.get_build(conn, tenant, build_id)["table_name"]
    columns_raw = detail["columns"]
    cleaner = RowCleaner([Column.from_dict(c) for c in columns_raw])

    received = loaded = rejected = 0
    reject_seq = 0
    # Two connections: one reads raw rows through a server-side cursor, the other writes with COPY.
    with pool.connection() as reader, pool.connection() as writer:
        with reader.transaction(), writer.transaction():
            repo.create_clean_table(writer, table, columns_raw)
            with repo.copy_clean_rows(writer, table, columns_raw) as rows_copy:
                rejects: list[tuple] = []
                for raw in repo.stream_raw_rows(reader, tenant, dataset):
                    received += 1
                    values, problems = cleaner.clean(raw)
                    if values is not None:
                        loaded += 1
                        rows_copy.write_row((loaded, raw.source_file, raw.source_row, *values))
                    else:
                        rejected += 1
                        for p in problems:
                            reject_seq += 1
                            rejects.append((build_id, reject_seq, p.source_file, p.source_row, p.column, p.value,
                                            p.reason))
            if rejects:
                with repo.copy_rejected(writer) as rej_copy:
                    for r in rejects:
                        rej_copy.write_row(r)
            repo.index_clean_table(writer, table)
            old_table = repo.swap_in_build(writer, tenant, dataset, version, build_id, (received, loaded, rejected))
    if old_table:
        with pool.connection() as conn:
            repo.drop_clean_table(conn, old_table)
    log.info("build succeeded", extra={"tenant": tenant, "build_id": build_id, "rows_received": received,
                                        "rows_loaded": loaded, "rows_rejected": rejected})
    return received, loaded, rejected


def get_job(pool: ConnectionPool, tenant: str, job_id: str) -> dict:
    with pool.connection() as conn:
        job = repo.get_build(conn, tenant, job_id) if is_uuid(job_id) else None
    if job is None:
        raise NotFound(f"no job {job_id!r}")
    job.pop("table_name")
    return job

