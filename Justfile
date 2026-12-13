# Justfile — cross-platform alternative to the Makefile.
#
# Self-host:  just start-image   (published image)
# Checkout:   just start         (builds locally)
# Native:     just setup && just start-local

python_cmd := if os() == "windows" { "python" }              else { "python3" }
python     := if os() == "windows" { "venv\\Scripts\\python" } else { "venv/bin/python" }
pip        := if os() == "windows" { "venv\\Scripts\\pip" }    else { "venv/bin/pip" }

# ---------------------------------------------------------------------------
# Docker
# ---------------------------------------------------------------------------

[private]
_ensure-docker:
    docker info

# Build this checkout and run it in the background.
start: _ensure-docker
    docker compose -f docker-compose.yml -f docker-compose.build.yml up --build -d
    @echo "RoleMule is running at http://localhost:8000"

# Pull and run the published image.
start-image: _ensure-docker
    docker compose pull
    docker compose up -d
    @echo "RoleMule is running at http://localhost:8000"

docker-build:
    docker compose -f docker-compose.yml -f docker-compose.build.yml build

docker-down:
    docker compose down

docker-reset:
    docker compose down -v

docker-logs:
    docker compose logs -f rolemule

# ---------------------------------------------------------------------------
# Native development
# ---------------------------------------------------------------------------

setup: _npm-install build-frontend
    {{python_cmd}} -m venv venv
    {{python}} -m pip install --upgrade pip
    {{python}} -m pip install -r requirements.txt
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
    {{python}} -m uvicorn main:app --host 127.0.0.1 --port 8000

dev: build-frontend
    {{python}} -m uvicorn main:app --reload --host 127.0.0.1 --port 8000

[working-directory: 'ui']
build-frontend:
    npm run build

test:
    {{python}} -m pytest tests/ -v

cli-test:
    {{pip}} install -e ".[cli]" -q
    {{python}} -m pytest tests/test_cli/ -v --override-ini="addopts="

lint:
    {{python}} -m ruff check .

backup:
    {{python}} scripts/backup.py
