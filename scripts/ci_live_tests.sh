#!/usr/bin/env bash
# Canonical live-server test run: boot uvicorn against a throwaway DB,
# wait for /health, run the root live-server suites, always tear down.
# Called by ci.yml (`live-tests` job) and release.yml. Local: `make live-test`.
#
# These files hardcode http://localhost:8000 and are excluded from the
# in-process coverage gate (scripts/ci_python_tests.sh) BY OMISSION —
# collecting them without a server yields connection errors, not skips.
# LLM-success paths skip via tests/live_server_helpers.py when no real
# GEMINI_API_KEY is configured (CI never has one).
set -euo pipefail

# Prefer the project venv when present (local `make live-test`); CI installs
# into the setup-python environment and has no venv/ dir, so fall back to PATH.
if [ -x venv/bin/python ]; then
  PY=(venv/bin/python)
else
  PY=(python3)
fi

export DATABASE_URL="${LIVE_TEST_DATABASE_URL:-sqlite+aiosqlite:///./data/live-test.db}"
export TESTING="${TESTING:-true}"
export DEBUG="${DEBUG:-true}"
export DISABLE_EMAIL_VERIFICATION="${DISABLE_EMAIL_VERIFICATION:-true}"
export ALLOWED_HOSTS="${ALLOWED_HOSTS:-localhost,127.0.0.1}"
export CORS_ORIGINS="${CORS_ORIGINS:-http://localhost:8000}"
export BASE_URL="${BASE_URL:-http://localhost:8000}"

DB_FILE="${DATABASE_URL#sqlite+aiosqlite:///./}"
rm -f "$DB_FILE" "$DB_FILE-wal" "$DB_FILE-shm"

if curl -fsS http://localhost:8000/health >/dev/null 2>&1; then
  echo "ERROR: something is already serving http://localhost:8000/health." >&2
  echo "Stop it first (the live suites need a server on their own throwaway DB)." >&2
  exit 1
fi

"${PY[@]}" scripts/init_db.py >/dev/null 2>&1 || "${PY[@]}" scripts/init_db.py

LOG_FILE="$(mktemp -t rolemule-live-tests.XXXXXX.log)"
"${PY[@]}" -m uvicorn main:app --host 127.0.0.1 --port 8000 >"$LOG_FILE" 2>&1 &
SERVER_PID=$!
cleanup() {
  kill "$SERVER_PID" >/dev/null 2>&1 || true
  wait "$SERVER_PID" 2>/dev/null || true
}
trap cleanup EXIT

for _ in $(seq 1 60); do
  if curl -fsS http://localhost:8000/health >/dev/null 2>&1; then
    break
  fi
  if ! kill -0 "$SERVER_PID" 2>/dev/null; then
    echo "ERROR: server exited during startup. Log:" >&2
    tail -50 "$LOG_FILE" >&2 || true
    exit 1
  fi
  sleep 1
done
if ! curl -fsS http://localhost:8000/health >/dev/null 2>&1; then
  echo "ERROR: server did not become healthy in 60s. Log:" >&2
  tail -50 "$LOG_FILE" >&2 || true
  exit 1
fi

set +e
"${PY[@]}" -m pytest \
  tests/test_auth.py tests/test_profile.py tests/test_applications.py \
  tests/test_api_key.py tests/test_tools.py tests/test_interview_prep.py \
  tests/test_websocket.py tests/test_workflow.py tests/test_workflow_e2e.py \
  -q --override-ini="addopts="
STATUS=$?
set -e

if [ "$STATUS" -ne 0 ]; then
  echo "--- server log (tail) ---" >&2
  tail -50 "$LOG_FILE" >&2 || true
fi
exit "$STATUS"
