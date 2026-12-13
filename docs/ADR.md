# ADR 1: How SchoolSync stores versions and clean tables

**Status:** accepted · **Date:** December 2026

## Context

Each school group sends data in its own shape. An AI suggests a table design per dataset, and some suggestions
are wrong. We must check them, keep every approved design as an immutable version, and build typed tables that
dashboards read. The constraints: Python, FastAPI and PostgreSQL only. A half-built table must never be visible.
One group must never see another's data. Names from client files are hostile. 250k rows must build in under 60 s.

## Decisions

1. **Rules are pure functions** (`schoolsync/rules`). Casting, checks, change types, row cleaning and join
   decisions take plain data and return plain data. They are tested without a database (77 unit tests). The
   **same casting code** runs in checks and in builds, so a value can't pass a check and then fail a build.

2. **One real, typed Postgres table per build**, `clean.b_<build uuid>`, with columns named by `meaning`.
   *Why not one JSONB table for everything?* Typed columns give real types, indexes and fast joins, and they are
   what "clean table" means to a dashboard. *Why not name tables after tenant/dataset?* Those come from
   requests. A UUID name plus a fixed list of meanings means no client text is ever an identifier, and we still
   quote everything with `psycopg.sql.Identifier`.

3. **Build aside, swap in.** A build creates its new table, COPYs rows in, records rejected values, and points
   `dataset_versions.current_build_id` at the new build, all in **one transaction**. Until it commits, readers
   keep the previous build (or get `409 not_built`). Rebuilding never duplicates rows: each build is a fresh
   table and the old one is dropped after the swap. A reader that loses that race retries once.

4. **Versions are rows in `dataset_versions`**, never updated. Numbering takes a per-dataset advisory lock, so
   concurrent approvals get 1, 2, 3. "Same design" is an order-independent key that ignores `confidence`, so
   the same design never makes a new version.

5. **Background builds run on an in-process thread pool**, with state in the `builds` table (the job). This is
   simple, needs no extra service, and the brief allows it. On start-up any `queued`/`running` job is marked
   `failed`, since its thread is gone.

6. **Streaming:** raw rows come through a server-side cursor in `(source_file, source_row)` order and go out
   with `COPY`. Memory stays flat, except the set of IDs seen. Green Valley attendance builds in ~2 s.

7. **Tenant isolation in two layers:** one FastAPI dependency maps the key to a tenant (401 / 404), and every
   repository function takes the tenant and filters by it.

8. **Bonus, activation:** a `dataset_activations` row marks the version readers see by default. Activating
   flips the current row in one transaction, after checking that no row is lost and that numeric totals over
   shared rows are unchanged. Rollback re-points to the previous row. Page cursors carry their version, so
   paging never mixes versions mid-switch.

9. **Plain SQL + a 40-line migration runner** instead of an ORM and Alembic. Every query is visible in
   `repo.py`, and migrations are ordered `.sql` files applied once each under an advisory lock.

## Consequences and what I'd change for 50 school groups and 10x data

- **Python casting caps throughput** at roughly 130k rows/s per build thread. At 10x, I'd push casting into SQL
  (`INSERT ... SELECT` with regex-guarded casts) and keep the Python version as the tested reference. Or I'd
  run builds in separate worker processes fed by a jobs table (`SELECT ... FOR UPDATE SKIP LOCKED`), so builds
  survive API restarts and scale out.
- **Thousands of clean tables:** one table per build is fine at this scale. At 50 groups I'd drop superseded
  builds on a schedule, move each group into its own schema, and consider partitioned tables.
- **`id_unique` keeps every ID in memory.** For very large files, do it in SQL (`GROUP BY ... HAVING count(*) > 1`).
- **API keys** live in `seed/tenants.json`. In production they'd be hashed in a table, with rotation.
