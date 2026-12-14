# Justfile — cross-platform alternative to the Makefile.
#
# Self-host:  just start-image   (published image)
# Checkout:   just start         (builds locally)
# Native:     just setup && just start-local

python_cmd := if os() == "windows" { "python" }              else { "python3" }
python3_cmd := if os() == "windows" { "python" }             else { "python3" }
python     := if os() == "windows" { "venv\\Scripts\\python" } else { "venv/bin/python" }
pip        := if os() == "windows" { "venv\\Scripts\\pip" }    else { "venv/bin/pip" }

# ---------------------------------------------------------------------------
# Docker
# ---------------------------------------------------------------------------

[private]
_ensure-docker:
    @if ! command -v docker >/dev/null 2>&1; then echo "ERROR: Docker is not installed."; echo "Download Docker Desktop: https://www.docker.com/products/docker-desktop/"; exit 1; fi
    @if ! docker info >/dev/null 2>&1; then echo "ERROR: Docker is not running. Start Docker Desktop and retry."; exit 1; fi

# Build this checkout and run it in the background.
start: _ensure-docker
    docker compose -f docker-compose.yml -f docker-compose.build.yml up --build -d
    @echo "RoleMule is running at http://localhost:8000"
    @echo "Logs: just docker-logs    Stop: just docker-down"

# Pull and run the published image.
start-image: _ensure-docker
    docker compose pull
    docker compose up -d
    @echo "RoleMule is running at http://localhost:8000"

docker-build:
    docker compose -f docker-compose.yml -f docker-compose.build.yml build

docker-up:
    docker compose -f docker-compose.yml -f docker-compose.build.yml up

docker-up-d:
    docker compose -f docker-compose.yml -f docker-compose.build.yml up -d

docker-down:
    docker compose down

docker-reset:
    docker compose down -v

docker-logs:
    docker compose logs -f rolemule

# ---------------------------------------------------------------------------
# Native development
# ---------------------------------------------------------------------------

[private]
_check-python:
    @{{python3_cmd}} -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" || (echo "ERROR: Python >= 3.11 is required (pyproject requires-python). Retry with: just --set python3_cmd=python3.13 setup" && exit 1)

setup: _check-python _npm-install build-frontend
    {{python3_cmd}} -m venv venv
    {{python}} -m pip install --upgrade pip
    {{python}} -m pip install -r requirements.txt
    {{python}} -m pip install -r requirements-dev.txt
    {{pip}} install -e ".[cli]" -q
    @echo "Setup complete. Start with: just start-local"

[private]
[working-directory: 'ui']
_npm-install:
    npm install

migrate:
    {{python}} scripts/init_db.py

migrate-status:
    {{python}} -c "import sqlite3; from pathlib import Path; from config.settings import get_database_settings; from sqlalchemy.engine import make_url; p = Path(make_url(get_database_settings().async_database_url).database); print('user_version =', sqlite3.connect(f'file:{p}?mode=ro', uri=True).execute('PRAGMA user_version').fetchone()[0] if p.exists() else '(no database yet)')"

start-local:
    {{python}} scripts/init_db.py
    DISABLE_EMAIL_VERIFICATION=true {{python}} -m uvicorn main:app --host 127.0.0.1 --port 8000

stop-local:
    @echo "Stop with Ctrl+C. All data is in ./data."

dev: build-frontend
    DISABLE_EMAIL_VERIFICATION=true {{python}} -m uvicorn main:app --reload --host 127.0.0.1 --port 8000

[working-directory: 'ui']
build-frontend:
    npm run build

# Build wheel + sdist into dist/ (frontend first so ui/static/dist ships). Not published.
package: build-frontend
    {{pip}} install -q build
    {{python}} -m build --outdir dist
    @echo "Packages written to dist/"

# Canonical in-process suite + CI coverage gate (single source:
# scripts/ci_python_tests.sh). NOT `pytest tests/`: root live-server tests
# need a server on localhost:8000 and are excluded by omission there;
# CLI tests have their own recipe below.
test:
    bash scripts/ci_python_tests.sh

cli-test:
    {{pip}} install -e ".[cli]" -q
    {{python}} -m pytest tests/test_cli/ -v --override-ini="addopts="

lint:
    {{python}} -m ruff check .

check-rules:
    {{python}} scripts/check_rules.py

# Verify every version mirror matches pyproject.toml (see RELEASING.md).
release-check:
    {{python}} scripts/release_version.py check

backup:
    {{python}} scripts/backup.py

# Delete the local SQLite database files (secrets.json and resumes are kept). Requires confirmation.
# Shebang recipe: normal lines run under `sh -cu` and just expands $ans itself,
# so the read variable would never bind.
db-reset:
    #!/bin/sh
    printf "Delete the local SQLite database files? [y/N] "
    read ans || exit 0
    [ "$ans" = "y" ] || exit 0
    {{python}} -c "from pathlib import Path; from sqlalchemy.engine import make_url; from config.settings import get_database_settings; db = Path(make_url(get_database_settings().async_database_url).database); [Path(f'{db}{s}').unlink(missing_ok=True) for s in ('', '-wal', '-shm')]; print(f'Database files removed: {db} (secrets and resumes kept).')"

clean:
    rm -rf venv __pycache__ .pytest_cache .ruff_cache
    find . -name "*.pyc" -delete

clean-frontend:
    rm -rf ui/static/dist
