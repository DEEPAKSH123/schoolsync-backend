# SchoolSync: schema registry and clean-table service

SchoolSync turns each school group's raw rows into clean, typed tables that dashboards can trust. An AI suggests
how to read a dataset (what each column means, its type, whether it can be empty, what makes a row unique). This
service checks that suggestion against the real rows, saves approved designs as numbered versions, builds a
typed table for a version in the background, and serves its rows. It also says whether two tables can be
joined without double counting.

The API is exactly `openapi.yaml`. Design decisions and trade-offs are in [docs/ADR.md](docs/ADR.md).

## Run it

You need Python 3.11+ and PostgreSQL 16. No Docker.

```bash
# 1. Two empty databases: one for the service, one for the tests
createuser -s schoolsync -P            # password: schoolsync (or use your own and edit .env)
createdb -O schoolsync schoolsync
createdb -O schoolsync schoolsync_test

# 2. Settings
cp .env.example .env                   # DATABASE_URL, TEST_DATABASE_URL, BASE_URL

# 3. Install, create tables, load data, start
make setup migrate seed run            # API on http://localhost:8000, docs at /docs
```

Every target reads `.env` (or the environment). `make seed-term2` loads the term 2 files.

On Windows, run the same commands inside WSL (Ubuntu): `sudo apt install python3-venv postgresql make`.

## Try it

```bash
KEY=gv_live_7f3a9c51e2   # seed/tenants.json maps keys to school groups
curl -s -X POST localhost:8000/v1/tenants/green_valley/suggestions \
  -H "X-Api-Key: $KEY" -H "Content-Type: application/json" \
  -d @suggestions/term_1/green_valley_attendance.json          # -> approved, version 1
curl -s -X POST localhost:8000/v1/tenants/green_valley/datasets/attendance/builds \
  -H "X-Api-Key: $KEY" -H "Content-Type: application/json" -d '{"version": 1}'   # -> job_id
curl -s localhost:8000/v1/tenants/green_valley/jobs/<job_id> -H "X-Api-Key: $KEY"
curl -s "localhost:8000/v1/tenants/green_valley/datasets/attendance/rows?limit=3" -H "X-Api-Key: $KEY"
```

## Tests

```bash
make test          # all three groups below
make test-unit     # the rules as pure functions: casting, checks, change types, cleaning, joins (no database)
make test-db       # the whole service in-process against TEST_DATABASE_URL (wiped and migrated by the tests)
make test-public   # the given tests/public against BASE_URL; starts the service if nothing is running there
```

The public tests check term 1 numbers until term 2 is loaded. So the full cycle is `make seed test`, then
`make seed-term2 test-public`.

## How the code is laid out

```
schoolsync/
  rules/       pure Python, no database: the logic the brief's rules describe
    design.py    a Column and what makes two designs "the same"
    casting.py   strings -> typed values (one implementation, used by checks AND builds)
    checks.py    the suggestion checks and the approved / needs_review / rejected decision
    changes.py   change types between versions, and when a change needs a person
    cleaning.py  one raw row -> one typed row or the reasons it is rejected
    joins.py     join kind and safe / unsafe
  db/
    repo.py      every SQL statement; every function takes the tenant and filters by it
    migrate.py   applies migrations/NNN_*.sql once each
  services/    glue: run the rules over rows from the database, in transactions
  api/         FastAPI routes, request schemas, the tenant check, problem+json errors, logs
migrations/    001 registry tables, 002 activation (bonus)
tests/unit, tests/integration, tests/public
```

A request flows `api` -> `services` -> (`rules` + `db.repo`). Rules never touch the database, and the API never
contains rules.

## Things worth knowing

- **Tenant isolation** is decided in one place, `tenant_of` in `api/app.py`. A missing or unknown key gets 401.
  A key used on another group's path gets 404 for everything. Below that, every query in `repo.py` filters by
  tenant, so a suggestion or job id from another group is simply not found.
- **No request text becomes SQL.** Clean tables are named `clean.b_<build uuid>` and their columns by `meaning`
  (a fixed list). Even those go through `psycopg.sql.Identifier`. Source column names are only ever JSON keys
  and query parameters.
- **Builds are swapped in, never edited in place.** A build writes a new table, then in the same transaction
  points the version at it. Readers see the old build until the commit. The old table is dropped afterwards.
- **Speed:** Green Valley attendance (250,000 rows) builds in about 2 seconds here. Rows are streamed with a
  server-side cursor and written with `COPY`.
- **Logs** are JSON lines with `request_id` and `tenant`. Send `X-Request-Id` to set your own.

## Assumptions I made

- In a build, duplicate IDs are compared on **typed** values, so `7` and `07` in an integer ID are the same
  student. The `id_unique` check compares trimmed raw text, as the contract says.
- `DD-Mon-YYYY` month names must be written like `Jul`, matching the format exactly.
- A value equal to the day-and-month swap of itself (e.g. `05/05/2026`) counts as ambiguous, by the letter of
  the rule.
- `GET .../versions` for a dataset with no saved versions is 404.
