# SchoolSync. On a machine with only Python 3.11+ and PostgreSQL 16:
#   make setup migrate seed run     starts the service on http://localhost:8000
#   make test                       runs unit, database and public tests
# Settings come from the environment or a .env file (see .env.example).

.PHONY: setup migrate seed seed-term2 run test test-unit test-db test-public

-include .env
export

VENV   ?= .venv
PY     := $(VENV)/bin/python
PORT   ?= 8000

setup:    ## create a virtual environment and install dependencies
	python3 -m venv $(VENV)
	$(PY) -m pip install --quiet --upgrade pip
	$(PY) -m pip install --quiet -r requirements-dev.txt

migrate:  ## create every table the service needs, on an empty database
	$(PY) -m schoolsync.db.migrate

seed:     ## load the term 1 raw rows
	$(PY) seed/load_seed.py

seed-term2: ## load the term 2 raw rows
	$(PY) seed/load_seed.py --term 2

run:      ## start the API on http://localhost:$(PORT)
	$(VENV)/bin/uvicorn schoolsync.main:app --host 0.0.0.0 --port $(PORT)

test: test-unit test-db test-public  ## everything

test-unit: ## pure rules, no database
	$(PY) -m pytest tests/unit -q

test-db:  ## the service in-process against TEST_DATABASE_URL (wiped and migrated by the tests)
	$(PY) -m pytest tests/integration -q

test-public: ## the given public tests against a running service (starts one if none is running)
	$(PY) scripts/run_public_tests.py
