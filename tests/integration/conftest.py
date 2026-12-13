"""Database tests: the whole service in-process (FastAPI TestClient) against TEST_DATABASE_URL.

The test database is wiped and migrated once per session, so never point TEST_DATABASE_URL at real data.
"""
from __future__ import annotations

import os
import time
import uuid

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from schoolsync.api.app import create_app
from schoolsync.config import Settings, _load_dotenv
from schoolsync.db.migrate import migrate

_load_dotenv()
TEST_DB = os.environ.get("TEST_DATABASE_URL", "")
KEYS = {"key_alpha": "alpha", "key_beta": "beta"}


@pytest.fixture(scope="session")
def db_url():
    if not TEST_DB:
        pytest.skip("set TEST_DATABASE_URL to run database tests")
    with psycopg.connect(TEST_DB, autocommit=True) as conn:
        conn.execute("DROP SCHEMA IF EXISTS clean CASCADE")
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("CREATE SCHEMA public")
    migrate(TEST_DB)
    return TEST_DB


@pytest.fixture(scope="session")
def client(db_url):
    app = create_app(Settings(database_url=db_url, api_keys=KEYS, build_workers=2, pool_size=8))
    with TestClient(app) as c:
        yield c


class Tenant:
    def __init__(self, client: TestClient, name: str, key: str):
        self.c, self.name, self.key = client, name, key

    def url(self, path: str) -> str:
        return f"/v1/tenants/{self.name}{path}"

    def get(self, path, **kw):
        return self.c.get(self.url(path), headers={"X-Api-Key": self.key}, **kw)

    def post(self, path, json=None, **kw):
        return self.c.post(self.url(path), json=json, headers={"X-Api-Key": self.key}, **kw)

    def suggest(self, dataset, columns, expect=201):
        r = self.post("/suggestions", {"dataset": dataset, "columns": columns})
        assert r.status_code == expect, r.text
        return r.json()

    def build(self, dataset, version, timeout=60):
        r = self.post(f"/datasets/{dataset}/builds", {"version": version})
        assert r.status_code == 202, r.text
        job_id = r.json()["job_id"]
        end = time.time() + timeout
        while time.time() < end:
            job = self.get(f"/jobs/{job_id}").json()
            if job["status"] in ("succeeded", "failed"):
                return job
            time.sleep(0.05)
        raise AssertionError("build timed out")

    def rows(self, dataset, **params):
        out, cursor = [], None
        while True:
            q = dict(params, limit=1000)
            if cursor:
                q["cursor"] = cursor
            r = self.get(f"/datasets/{dataset}/rows", params=q)
            assert r.status_code == 200, r.text
            out += r.json()["rows"]
            cursor = r.json()["next_cursor"]
            if not cursor:
                return out


@pytest.fixture(scope="session")
def alpha(client):
    return Tenant(client, "alpha", "key_alpha")


@pytest.fixture(scope="session")
def beta(client):
    return Tenant(client, "beta", "key_beta")


@pytest.fixture
def add_rows(db_url):
    """Insert raw rows for a new dataset; returns its name."""
    def add(tenant: str, rows: list[dict], name: str | None = None, source_file: str = "f.csv") -> str:
        name = name or f"ds_{uuid.uuid4().hex[:10]}"
        with psycopg.connect(db_url, autocommit=True) as conn, conn.cursor() as cur:
            cur.executemany("INSERT INTO raw_records (tenant_id, dataset, source_file, source_row, row_data) "
                            "VALUES (%s, %s, %s, %s, %s)",
                            [(tenant, name, source_file, i, Jsonb(r)) for i, r in enumerate(rows, 1)])
        return name
    return add


def col(source, meaning, type_="text", empty=False, pid=False, **extra):
    return {"source_name": source, "meaning": meaning, "type": type_, "can_be_empty": empty, "part_of_id": pid,
            **extra}
