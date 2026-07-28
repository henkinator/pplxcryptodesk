.PHONY: install hooks fmt lint type test check run up down logs

install:
	python3 -m venv .venv
	.venv/bin/pip install --upgrade pip
	.venv/bin/pip install -e ".[dev]"

hooks:
	git config core.hooksPath .githooks
	@echo "pre-push hook installed (runs ruff, black, mypy, pytest before pushing to main)"

fmt:
	.venv/bin/black src tests

lint:
	.venv/bin/ruff check src tests

type:
	.venv/bin/mypy src

test:
	.venv/bin/pytest -q --cov=desk --cov-report=term-missing

check: lint
	.venv/bin/black --check src tests
	$(MAKE) type
	$(MAKE) test

run:
	.venv/bin/python -m desk.cli run

up:
	docker compose up -d

down:
	docker compose down

logs:
	docker compose logs -f --tail=200
