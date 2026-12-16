# Justfile — cross-platform alternative to the Makefile.
#
# Self-host:  just start-image   (published image)
# Checkout:   just start         (builds locally)
# Native:     just setup && just start-local

python_cmd := if os() == "windows" { "python" }              else { "python3" }
python3_cmd := if os() == "windows" { "python" }             else { "python3" }
python     := if os() == "windows" { "venv\\Scripts\\python" } else { "venv/bin/python" }
pip        := if os() == "windows" { "venv\\Scripts\\pip" }    else { "venv/bin/pip" }

# Run recipes in PowerShell on Windows so `just start`/`just start-image`
# work in a stock PowerShell session without Git Bash providing `sh`
# (just otherwise fails with "could not find the shell `sh`").
set windows-shell := ["powershell.exe", "-NoLogo", "-Command"]

# Env-prefix syntax differs: `VAR=true cmd` (sh) vs `$env:VAR='true'; cmd` (PowerShell).
disable_email_verification := if os() == "windows" { "$env:DISABLE_EMAIL_VERIFICATION='true'; " } else { "DISABLE_EMAIL_VERIFICATION=true " }

# ---------------------------------------------------------------------------
# Docker
# ---------------------------------------------------------------------------

# Plain `docker info` only: identical under sh and PowerShell, so the Docker
# path needs no Unix shell on Windows. Its own error message tells the user
# to install Docker Desktop / start the Docker daemon.
[private]
_ensure-docker:
    docker info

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
    @{{python3_cmd}} -c "import sys; ok = sys.version_info >= (3, 11); print('ERROR: Python >= 3.11 is required (pyproject requires-python). Retry with: just --set python3_cmd python3.13 setup') if not ok else None; sys.exit(0 if ok else 1)"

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
    {{disable_email_verification}}{{python}} -m uvicorn main:app --host 127.0.0.1 --port 8000

stop-local:
    @echo "Stop with Ctrl+C. All data is in ./data."

dev: build-frontend
    {{disable_email_verification}}{{python}} -m uvicorn main:app --reload --host 127.0.0.1 --port 8000

[working-directory: 'ui']
build-frontend:
    npm run build

# Build wheel + sdist into dist/ (frontend first so ui/static/dist ships). Not published.
package: build-frontend
    {{pip}} install -q build
    {{python}} -m build --outdir dist
    @echo "Packages written to dist/"

# Canonical in-process suite + CI coverage gate (single source:
# scripts/ci_python_tests.sh; needs a Unix shell — Git Bash/WSL2 on Windows).
# NOT `pytest tests/`: root live-server tests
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
# so the read variable would never bind. (Windows: needs Git Bash/WSL2 for `sh`.)
db-reset:
    #!/bin/sh
    printf "Delete the local SQLite database files? [y/N] "
    read ans || exit 0
    [ "$ans" = "y" ] || exit 0
    {{python}} -c "from pathlib import Path; from sqlalchemy.engine import make_url; from config.settings import get_database_settings; db = Path(make_url(get_database_settings().async_database_url).database); [Path(f'{db}{s}').unlink(missing_ok=True) for s in ('', '-wal', '-shm')]; print(f'Database files removed: {db} (secrets and resumes kept).')"

# Via the system Python (not `rm`/`find`) so this also works under the
# Windows PowerShell shell above.
clean:
    {{python3_cmd}} -c "import pathlib, shutil; [shutil.rmtree(p, ignore_errors=True) for p in ('venv', '__pycache__', '.pytest_cache', '.ruff_cache')]; [p.unlink(missing_ok=True) for p in pathlib.Path('.').rglob('*.pyc')]"

clean-frontend:
    {{python3_cmd}} -c "import shutil; shutil.rmtree('ui/static/dist', ignore_errors=True)"
