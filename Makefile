# RoleMule — self-hosted and contributor commands.
#
# Self-host (published image):
#   docker compose up -d        -> http://localhost:8000
#
# From a checkout (builds the image locally):
#   make start
#
# Native development:
#   make setup && make start-local

.PHONY: start start-image start-local stop-local setup dev test cli-test live-test lint check-rules release-check clean clean-frontend \
        build-frontend package migrate migrate-status backup db-reset \
        docker-build docker-up docker-up-d docker-down docker-logs docker-reset \
        _ensure_docker

VENV := venv
# Interpreter used to create the venv; pyproject requires >=3.11.
# Override when the default python3 is older: make setup PYTHON3=python3.13
PYTHON3 ?= python3
PYTHON := $(VENV)/bin/python
PIP := $(VENV)/bin/pip
COMPOSE_BUILD := docker compose -f docker-compose.yml -f docker-compose.build.yml

# =============================================================================
# SELF-HOST — Docker (no Python, Node, Postgres, or Redis on the host)
# =============================================================================

# Build this checkout and run it in the background.
start:
	@$(MAKE) _ensure_docker
	$(COMPOSE_BUILD) up --build -d
	@echo ""
	@echo "RoleMule is running at http://localhost:8000"
	@echo "Logs: make docker-logs    Stop: make docker-down"

# Pull the published image and run it (end-user path).
start-image:
	@$(MAKE) _ensure_docker
	docker compose pull
	docker compose up -d
	@echo ""
	@echo "RoleMule is running at http://localhost:8000"

_ensure_docker:
	@if ! command -v docker >/dev/null 2>&1; then \
		echo "ERROR: Docker is not installed."; \
		echo "Download Docker Desktop: https://www.docker.com/products/docker-desktop/"; \
		exit 1; \
	fi
	@if ! docker info >/dev/null 2>&1; then \
		echo "ERROR: Docker is not running. Start Docker Desktop and retry."; \
		exit 1; \
	fi

docker-build:
	$(COMPOSE_BUILD) build

docker-up:
	$(COMPOSE_BUILD) up

docker-up-d:
	$(COMPOSE_BUILD) up -d

docker-down:
	docker compose down

docker-logs:
	docker compose logs -f rolemule

# Stop and DELETE the data volume (full reset — no backup is taken; run `make backup` first if needed).
docker-reset:
	docker compose down -v

# =============================================================================
# NATIVE DEVELOPMENT (contributors)
# =============================================================================

setup:
	@$(PYTHON3) -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" || { echo "ERROR: Python >= 3.11 is required (pyproject requires-python); found $$($(PYTHON3) --version 2>&1). Retry with: make setup PYTHON3=python3.13"; exit 1; }
	$(PYTHON3) -m venv $(VENV)
	$(PYTHON) -m pip install --upgrade pip
	$(PYTHON) -m pip install -r requirements.txt
	$(PYTHON) -m pip install -r requirements-dev.txt
	$(PIP) install -e ".[cli]" -q
	@if [ -f "ui/package.json" ]; then cd ui && npm install; fi
	@$(MAKE) build-frontend
	@echo "Setup complete. Start with: make start-local"

# Create/verify the SQLite schema.
migrate:
	$(PYTHON) scripts/init_db.py

migrate-status:
	$(PYTHON) -c "import sqlite3; from pathlib import Path; from config.settings import get_database_settings; from sqlalchemy.engine import make_url; p = Path(make_url(get_database_settings().async_database_url).database); print('user_version =', sqlite3.connect(f'file:{p}?mode=ro', uri=True).execute('PRAGMA user_version').fetchone()[0] if p.exists() else '(no database yet)')"

start-local:
	@$(MAKE) migrate
	DISABLE_EMAIL_VERIFICATION=true $(PYTHON) -m uvicorn main:app --host 127.0.0.1 --port 8000

stop-local:
	@echo "Stop with Ctrl+C. All data is in ./data."

dev:
	@$(MAKE) build-frontend
	DISABLE_EMAIL_VERIFICATION=true $(PYTHON) -m uvicorn main:app --reload --host 127.0.0.1 --port 8000

build-frontend:
	cd ui && npm run build

# Build wheel + sdist into dist/ (frontend first so ui/static/dist ships). Not published.
package:
	@$(MAKE) build-frontend
	$(PIP) install -q build
	$(PYTHON) -m build --outdir dist
	@echo "Packages written to dist/"

# Canonical in-process suite + CI coverage gate (single source:
# scripts/ci_python_tests.sh). NOT `pytest tests/`: root live-server tests
# need a server on localhost:8000 and are excluded by omission there;
# CLI tests have their own target below. See .claude/rules/unit-testing.mdc.
test:
	bash scripts/ci_python_tests.sh

cli-test:
	$(PIP) install -e ".[cli]" -q
	$(PYTHON) -m pytest tests/test_cli/ -v --override-ini="addopts="

# Root live-server suites against a booted uvicorn on a throwaway DB
# (scripts/ci_live_tests.sh — also the CI `live-tests` job). Port 8000
# must be free; LLM-success paths skip without a real GEMINI_API_KEY.
live-test:
	bash scripts/ci_live_tests.sh

lint:
	$(PYTHON) -m ruff check .

check-rules:
	$(PYTHON) scripts/check_rules.py

# Verify every version mirror matches pyproject.toml (see RELEASING.md).
release-check:
	$(PYTHON) scripts/release_version.py check

# Copy the data directory (SQLite, secrets, resumes) to a tarball.
backup:
	$(PYTHON) scripts/backup.py

# Delete the local SQLite database files (secrets.json and resumes are kept). Requires confirmation.
db-reset:
	@printf "Delete the local SQLite database files? [y/N] " && read ans && [ "$$ans" = "y" ] || exit 0
	$(PYTHON) -c "from pathlib import Path; from sqlalchemy.engine import make_url; from config.settings import get_database_settings; db = Path(make_url(get_database_settings().async_database_url).database); [Path(f'{db}{s}').unlink(missing_ok=True) for s in ('', '-wal', '-shm')]; print(f'Database files removed: {db} (secrets and resumes kept).')"

clean:
	rm -rf $(VENV) __pycache__ .pytest_cache .ruff_cache
	find . -name "*.pyc" -delete

clean-frontend:
	rm -rf ui/static/dist
