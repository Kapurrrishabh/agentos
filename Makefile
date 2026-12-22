PYTHON := .venv/bin/python

.PHONY: test lint docs doctor cli wheel

test:
	cd backend && $(PYTHON) -m pytest -q

lint:
	cd backend && $(PYTHON) -m ruff check app

docs:
	cd backend && $(PYTHON) ../scripts/generate_cli_docs.py

doctor:
	cd backend && $(PYTHON) -m app doctor

cli:
	cd backend && $(PYTHON) -m app --help

wheel:
	cd backend && $(PYTHON) -m pip wheel --no-deps --wheel-dir ../dist .
