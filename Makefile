# make demo            two-tenant demo on SQLite. No Docker, no key, no account
# make demo-postgres   the same demo on PostgreSQL in a throwaway container (needs Docker)
# make test            every test. PostgreSQL tests need Docker or TEST_POSTGRES_URL
# make lint            check only, never rewrites
# make mutation        break 14 protections one at a time and check that a test notices (needs Docker)
# make bench           every measurement, about 16 minutes (needs Docker)
# make tables          rewrite the result tables in the docs from the result files
# make record          re-create the screenshots, video and replay from a real run (needs Docker)
# make compose-check   build and start the compose stack, attack it, remove it
# make lock            pin every dependency again (needs uv)
PYTHON ?= python3
PY := .venv/bin/python

.PHONY: demo demo-postgres test lint mutation bench tables record compose-check lock
demo: .venv/ready
	$(PY) -m demo

demo-postgres: .venv/ready
	$(PY) -m demo --postgres

test: .venv/dev
	$(PY) -m pytest -q -rs

lint: .venv/dev
	$(PY) -m ruff check .
	$(PY) scripts/result_tables.py --check

mutation: .venv/dev
	$(PY) scripts/mutation_check.py

bench: .venv/dev
	PY=$(PY) scripts/bench.sh
	$(PY) scripts/result_tables.py

tables: .venv/dev
	$(PY) scripts/result_tables.py

record: .venv/dev
	$(PY) -m demo.record

compose-check:
	scripts/compose_check.sh

lock:
	uv pip compile -q --universal --python-version 3.12 requirements.in -o requirements.txt
	uv pip compile -q --universal --python-version 3.12 requirements-dev.in -o requirements-dev.txt

.venv/ready: requirements.txt
	@$(PYTHON) -c 'import sys; sys.exit(sys.version_info < (3, 12))' || \
	  (echo "Python 3.12 or newer is needed. Try: make $(MAKECMDGOALS) PYTHON=python3.13"; exit 1)
	$(PYTHON) -m venv .venv
	$(PY) -m pip install -q -r requirements.txt
	touch $@

.venv/dev: .venv/ready requirements-dev.txt
	$(PY) -m pip install -q -r requirements-dev.txt
	$(PY) -m playwright install chromium
	touch $@
