PYTHON := .venv/bin/python

.PHONY: migrate test doctor cli

migrate:
	cd backend && .venv/bin/alembic upgrade head

test:
	cd backend && .venv/bin/pytest -q

doctor:
	cd backend && $(PYTHON) -m app doctor

cli:
	cd backend && $(PYTHON) -m app --help
