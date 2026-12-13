#!/usr/bin/env bash
# Self-host smoke test: run the image with NO .env and a throwaway volume,
# verify /health, offline (vendored) assets, clean logs, and data persistence
# across a container restart.
#
# Usage: scripts/selfhost_smoke.sh [image]
# Env:   SMOKE_PORT (default 18000)
set -euo pipefail

IMG=${1:-ghcr.io/eliornl/rolemule:latest}
PORT=${SMOKE_PORT:-18000}
NAME=rolemule-smoke-$$
VOL=rolemule-smoke-$$
BASE="http://127.0.0.1:${PORT}"

cleanup() {
  docker rm -f "$NAME" >/dev/null 2>&1 || true
  docker volume rm "$VOL" >/dev/null 2>&1 || true
}
trap cleanup EXIT

wait_healthy() {
  for _ in $(seq 1 60); do
    if curl -fsS "$BASE/health" >/dev/null 2>&1; then
      return 0
    fi
    sleep 1
  done
  echo "Container did not become healthy in time" >&2
  docker logs "$NAME" >&2 || true
  return 1
}

docker volume create "$VOL" >/dev/null
docker run -d --name "$NAME" -p "127.0.0.1:${PORT}:8000" -v "$VOL":/app/data "$IMG" >/dev/null

wait_healthy

# /health always returns HTTP 200 — assert the BODY is healthy, not just reachable.
if ! curl -fsS "$BASE/health" | grep -q '"status": *"healthy"'; then
  echo "FAIL: /health body does not report status=healthy" >&2
  curl -fsS "$BASE/health" >&2 || true
  exit 1
fi

INDEX=$(curl -fsS "$BASE/")
if ! grep -q "vendor/bootstrap" <<<"$INDEX"; then
  echo "FAIL: index page does not reference the vendored Bootstrap asset" >&2
  exit 1
fi
if grep -q "fonts.googleapis" <<<"$INDEX"; then
  echo "FAIL: index page still loads Google Fonts (not offline-capable)" >&2
  exit 1
fi
if docker logs "$NAME" 2>&1 | grep -qiE "failed to connect|connection refused|connection error|database connection failed|smtp not configured"; then
  echo "FAIL: startup logs show connection failures / missing SMTP" >&2
  docker logs "$NAME" >&2 || true
  exit 1
fi
if ! docker exec "$NAME" test -f /app/data/secrets.json; then
  echo "FAIL: secrets.json was not auto-generated" >&2
  exit 1
fi

docker restart "$NAME" >/dev/null
wait_healthy

if ! docker exec "$NAME" test -f /app/data/secrets.json; then
  echo "FAIL: data did not survive container restart" >&2
  exit 1
fi

echo "self-host smoke OK"
