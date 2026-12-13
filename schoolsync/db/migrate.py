"""A small migration runner: applies migrations/NNN_*.sql in order, once each, each in its own transaction.

    python -m schoolsync.db.migrate            # uses DATABASE_URL
"""
from __future__ import annotations

import sys

import psycopg

from ..config import ROOT, load_settings

MIGRATIONS = ROOT / "migrations"
LOCK_ID = 7_400_001  # advisory lock so two processes never migrate at once


def migrate(url: str) -> list[str]:
    applied: list[str] = []
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations ("
                     " name TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT now())")
        conn.execute("SELECT pg_advisory_lock(%s)", (LOCK_ID,))
        try:
            done = {r[0] for r in conn.execute("SELECT name FROM schema_migrations")}
            for path in sorted(MIGRATIONS.glob("*.sql")):
                if path.name in done:
                    continue
                with conn.transaction():
                    conn.execute(path.read_text())
                    conn.execute("INSERT INTO schema_migrations (name) VALUES (%s)", (path.name,))
                applied.append(path.name)
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (LOCK_ID,))
    return applied


def main() -> None:
    url = sys.argv[1] if len(sys.argv) > 1 else load_settings().database_url
    applied = migrate(url)
    print("Applied: " + ", ".join(applied) if applied else "Database is up to date.")


if __name__ == "__main__":
    main()
