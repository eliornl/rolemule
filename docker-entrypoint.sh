#!/bin/sh
# Create/upgrade the SQLite schema, then start the single uvicorn worker.
set -e
cd /app
python scripts/init_db.py
exec "$@"
