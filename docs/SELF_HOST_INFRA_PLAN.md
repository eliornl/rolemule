# RoleMule — 100% Self-Hosted Infrastructure Plan

> **Status: implemented (2026-12).** This document is the historical plan for the
> self-hosted build (SQLite-only, `models/schema_version.py`, in-process LocalKV).
> Kept for rationale; for current behavior see `docs/SELF_HOSTING.md` and
> `.claude/rules/database-patterns.mdc`. The runner sketch in §5 differs from the
> shipped implementation (atomic per-version apply, downgrade rejection).

**Scope:** infrastructure only. **No frontend redesign, no flow changes, no feature/tool removals.** Every tab, agent, tool, and screen stays exactly where it is.

**Goal:** a non-technical person can run RoleMule on their own machine with one command, no `.env` editing, no Redis, no PostgreSQL, no PostHog, no SMTP, no OAuth, no Cloud Tasks, and no internet dependency for the UI.

---

## 1. Definition of done

A fresh machine with Docker installed can do this:

```bash
docker run -d --name rolemule \
  -p 127.0.0.1:8000:8000 \
  -v rolemule-data:/app/data \
  ghcr.io/eliornl/rolemule:latest
```

Then open `http://localhost:8000`, register, complete the profile, add an AI key (or point at Ollama), and use every existing feature.

Acceptance criteria:

- [x] No `.env` file, no `make`, no `just`, no repo clone required.
- [x] No Redis, PostgreSQL, PostHog, SMTP, Google OAuth, Cloud Tasks, or Cloud Scheduler process/config.
- [x] The UI loads with the network cable unplugged (fonts, Bootstrap CSS/JS, icons all local).
- [x] All existing pages/tabs/tools behave exactly as they do today.
- [x] Data survives container restart and `docker compose up --pull always`.
- [x] One folder (`/app/data` or `./data`) contains everything needed for backup/restore.
- [x] A fresh install and an upgrade both work without manual SQL.
- [x] Logs contain no “Redis not available”, “PostgreSQL connection failed”, or missing-SMTP warnings.
- [x] AI is the only optional outbound dependency; local Ollama works with zero keys.

---

## 2. Current state — what is already done vs. what still blocks

Already simplified by the in-progress work:

- SQLite is the default `DATABASE_URL`.
- `create_all` is used for SQLite; Alembic is only for PostgreSQL.
- `utils/local_kv.py` provides Redis-like methods in-process.
- `REDIS_URL=""` is accepted; PostHog and email verification default off.
- Docker Compose is a single service; CI runs SQLite with no Redis.

What still blocks a non-technical install:

| # | Blocker | Where |
|---|---|---|
| 1 | App refuses to start without `JWT_SECRET` and `ENCRYPTION_KEY` | `config/settings.py` |
| 2 | `docker compose` requires `.env` (`env_file: .env`) | `docker-compose.yml` |
| 3 | 136-line env template; `TESTING=true` and `DEBUG=true` in the local path | `.env.local.example`, `Makefile` |
| 4 | Redis package imported unconditionally; Redis path still exists | `utils/redis_client.py`, `requirements.in` |
| 5 | PostgreSQL path still exists (asyncpg, JSONB, pool kwargs, Alembic, libpq) | `config/settings.py`, `models/database.py`, `utils/database.py`, `Dockerfile` |
| 6 | 27 Alembic migrations are dead weight for SQLite | `alembic/`, `alembic.ini` |
| 7 | Cloud Tasks / Scheduler code and branches | `utils/cloud_tasks.py`, `api/workflow.py`, `config/settings.py` |
| 8 | Bootstrap + Google Fonts loaded from CDNs | `ui/base.html`, `ui/dashboard/interview-prep.html` |
| 9 | Local HTTP gets production security headers (`HSTS`, `upgrade-insecure-requests`) | `main.py`, `config/settings.py#is_production` |
| 10 | Docker builds locally, publishes on `0.0.0.0`, installs LibreOffice + libpq, can bake in `data/` | `docker-compose.yml`, `Dockerfile`, `.dockerignore` |
| 11 | Data split across 4 host directories (`data`, `logs`, `uploads`, `generated`) | `docker-compose.yml`, `main.py` |
| 12 | No schema-upgrade path without Alembic/Postgres | `scripts/run_alembic.py` |

---

## 3. Target runtime

```
Docker (one container, one worker)
  |
  +-- FastAPI / uvicorn :8000
  |     +-- SQLite  /app/data/rolemule.db   (WAL, busy_timeout)
  |     +-- In-process KV (rate limits, locks, caches, token revocation)
  |     +-- BackgroundTasks (workflows)
  |     +-- Local static assets (Bootstrap, fonts, icons, JS/CSS bundles)
  |
  +-- /app/data
        rolemule.db
        secrets.json          # auto-generated, 0600
        user_resumes/
        exports/              # optional
        logs/                 # only if file logging enabled
        backups/              # automatic pre-migration snapshots
```

No services to link. One process, one volume, one port.

### Runtime modes

| | `local` (default) | `server` (opt-in) |
|---|---|---|
| `ROLEMULE_MODE` | `local` | `server` |
| Bind | `127.0.0.1:8000` | `0.0.0.0:8000` behind proxy |
| HSTS / upgrade-insecure | off | on only when `BASE_URL` is HTTPS |
| Secure cookies | off | on |
| GCP error reporting | off | optional |
| Rate limits | in-process, relaxed | in-process, normal |
| Email/SMTP/OAuth | unused | optional |
| Workers | 1 | 1 |

`is_production` becomes `ROLEMULE_MODE == "server"`, not `not DEBUG`. This fixes the current footgun where `DEBUG=false` on `http://localhost` adds HSTS and `upgrade-insecure-requests`, which can break local asset loading.

---

## 4. Workstream A — Zero-config startup

### A1. Auto-generate and persist secrets

Add `utils/runtime_secrets.py`:

```python
DATA_DIR = Path(os.getenv("ROLEMULE_DATA_DIR", "data"))
SECRETS_FILE = DATA_DIR / "secrets.json"

def get_or_create_secret(name: str, factory: Callable[[], str]) -> str:
    if env := os.getenv(name):
        return env
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    data = json.loads(SECRETS_FILE.read_text()) if SECRETS_FILE.exists() else {}
    if name in data:
        return data[name]
    data[name] = factory()
    tmp = SECRETS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    os.chmod(tmp, 0o600)
    tmp.replace(SECRETS_FILE)
    return data[name]
```

Change `config/settings.py`:

```python
jwt_secret: str = Field(default_factory=lambda: get_or_create_secret(
    "JWT_SECRET", lambda: secrets.token_urlsafe(48)))
encryption_key: str = Field(default_factory=lambda: get_or_create_secret(
    "ENCRYPTION_KEY", lambda: Fernet.generate_key().decode()))
```

Keep `env_file=".env"` so existing installs still work. Env vars always win, **except** placeholder values (`REPLACE_WITH_*`), which must be treated as unset and replaced with generated secrets.

Remove from `main.py` lifespan:

- the “ENCRYPTION_KEY must be set in production” hard failure (auto-generated now);
- the impossible `is_production and debug` check;
- the Redis TLS check;
- the required-directory loop for `logs/uploads/generated` (data dir layout replaces it).

### A2. Local defaults, not a 136-line template

`config/settings.py` defaults:

```python
rolemule_mode: Literal["local", "server"] = "local"   # env: ROLEMULE_MODE
database_url = f"sqlite+aiosqlite:///{DATA_DIR}/rolemule.db"
user_resume_storage_dir = f"{DATA_DIR}/user_resumes"
log_dir = f"{DATA_DIR}/logs"
log_file_enabled = False
debug = False
testing = False
disable_email_verification = True
posthog_enabled = False
base_url = "http://localhost:8000"
allowed_hosts = ["localhost", "127.0.0.1"]
cors_origins = ["http://localhost:8000"]
```

`ROLEMULE_DATA_DIR` defaults to `./data` natively and `/app/data` in Docker.

Shrink `.env.local.example` to ~15 lines of **optional** overrides (AI keys, Ollama URL, LAN host). It should no longer be a prerequisite. Delete comments about Redis/Postgres/Cloud Tasks.

### A3. Makefile/Justfile

- `start-local` must **not** set `TESTING=true`. That relaxes rate limits and changes behavior. Use `DISABLE_EMAIL_VERIFICATION=true` only (already the default).
- `make start` should not create `.env`; it should pull/run the image. Keep `make setup/dev/test` for contributors.
- Keep `make migrate` as an alias for `python scripts/init_db.py`.

### Acceptance

```bash
rm -rf /tmp/rm-data
ROLEMULE_DATA_DIR=/tmp/rm-data python -m uvicorn main:app --port 8000
# no .env, no env vars -> starts, creates /tmp/rm-data/secrets.json + rolemule.db
```

---

## 5. Workstream B — One-command Docker

### B1. Compose becomes a runtime file, not a build file

```yaml
services:
  rolemule:
    image: ghcr.io/eliornl/rolemule:latest
    container_name: rolemule
    restart: unless-stopped
    ports:
      - "127.0.0.1:8000:8000"
    volumes:
      - rolemule-data:/app/data
    environment:
      ROLEMULE_DATA_DIR: /app/data
    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health')"]
      interval: 30s
      timeout: 5s
      retries: 3
      start_period: 30s

volumes:
  rolemule-data:
```

- No `env_file`.
- No `build:` in the user-facing file.
- Loopback port mapping by default.
- Named volume, so Linux permissions are handled by the image’s `/app/data` ownership.

Keep `docker-compose.build.yml` for contributors:

```yaml
services:
  rolemule:
    build: .
```

### B2. Dockerfile diet

- Remove `libpq-dev` (builder) and `libpq5`, `libreoffice-writer`, `fonts-liberation` (runtime).
- ODT export still works through the pure-Python `odfpy` fallback in `utils/cv_odt_export.py`; CV optimizer already falls back to DOCX. No UI/flow change.
- Create `/app/data` owned by `appuser` before declaring the volume, so a named volume inherits writable ownership.
- Copy only what runtime needs: app code, `ui/static/dist`, `site` if served, `scripts/init_db.py`.
- Entrypoint:
  ```sh
  python scripts/init_db.py        # create_all + lightweight migrations + backup
  exec python -m uvicorn main:app --host 0.0.0.0 --port 8000 --workers 1
  ```
- Healthcheck uses Python stdlib; no `curl` package.
- Target image: well under 400 MB; no compilers, no LibreOffice, no Node in the final stage.

### B3. `.dockerignore` hygiene

Add:

```
data/
coverage.json
coverage.xml
coverage_test_api.json
sandbox-just-test/
```

Right now a developer’s local `data/rolemule.db` can be copied into the image. That must never happen.

### B4. Publish a prebuilt image

Add `.github/workflows/release.yml`:

- trigger on tag `v*`;
- `docker/setup-buildx-action` + `docker/build-push-action`;
- platforms `linux/amd64,linux/arm64`;
- push `ghcr.io/eliornl/rolemule:latest` and `:<tag>`;
- attach `docker-compose.yml` and a checksum to the release.

End users never run `docker build`, so no Node/compiler needed on their machine.

### B5. Native fallback

Docker is the documented path. Keep `make start-local` for Python users but stop presenting it as the primary install. A future optional `uvx rolemule` launcher can reuse the prebuilt wheel; not required for this plan.

---

## 6. Workstream C — SQLite-only data layer

### C1. Settings

- `validate_database_url` accepts `sqlite` / `sqlite+aiosqlite` only.
- If `DATABASE_URL` starts with `postgresql`, fail with one clear message: “This build is SQLite-only. Remove DATABASE_URL or import your data with scripts/import_postgres.py.”
- Delete `redis_url`, `redis_session_db`, `cloud_tasks_*`, `cloud_scheduler_secret`.
- Delete `DatabaseSettings.sync_database_url` and `redis_connection_params`.
- `connection_pool_params` becomes:

```python
{
    "poolclass": NullPool,
    "connect_args": {"check_same_thread": False},
}
```

### C2. SQLite PRAGMAs

In `utils/database.py`, register a connect listener:

```python
@event.listens_for(engine.sync_engine, "connect")
def _set_sqlite_pragmas(dbapi_conn, _):
    cur = dbapi_conn.cursor()
    cur.execute("PRAGMA journal_mode=WAL")
    cur.execute("PRAGMA synchronous=NORMAL")
    cur.execute("PRAGMA foreign_keys=ON")
    cur.execute("PRAGMA busy_timeout=5000")
    cur.execute("PRAGMA temp_store=MEMORY")
    cur.close()
```

Why: the workflow runs in a background task while the UI polls; WAL + busy_timeout prevents “database is locked” under normal single-user load. Keep `--workers 1`; add a startup warning if `WEB_CONCURRENCY > 1`.

### C3. Models

- `models/database.py`: `JSONType = JSON` (drop `JSONB` import and `.with_variant`).
- Keep `Uuid`, `Index`, `CheckConstraint`.
- Keep only `sqlite_where` on partial indexes; drop `postgresql_where`.
- No table/schema changes in this plan; all columns and features stay.

### C4. Replace Alembic with a tiny schema-version runner

`scripts/init_db.py`:

```python
CURRENT_VERSION = 1
MIGRATIONS = {
    # 2: ["ALTER TABLE ..."],
}

async def init():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        current = await conn.scalar(text("PRAGMA user_version")) or 0
        if current == 0:
            await conn.execute(text(f"PRAGMA user_version = {CURRENT_VERSION}"))
            return
        for version in range(current + 1, CURRENT_VERSION + 1):
            for sql in MIGRATIONS.get(version, []):
                await conn.execute(text(sql))
            await conn.execute(text(f"PRAGMA user_version = {version}"))
```

- Fresh DB: `create_all`, stamp current version.
- Existing DB: apply only new steps.
- Before applying steps, copy the DB to `data/backups/rolemule-YYYYMMDD-HHMMSS.db` (keep last 3).
- Idempotent; safe to run on every container start.
- Delete `alembic/`, `alembic.ini`, `alembic` dependency, and `scripts/run_alembic.py`.
- `docker-entrypoint.sh` and `make migrate` call `scripts/init_db.py`.

### C5. Postgres escape hatch

If someone actually has a Postgres install, provide `scripts/import_postgres.py` as a one-time exporter (or explicitly document “export to CSV, start fresh”). Do not keep a second runtime path for a self-hosted app that will never use it.

---

## 7. Workstream D — Remove Redis completely

### D1. Backend

Rewrite `utils/redis_client.py` as a compatibility shim over `LocalKV` (30 modules import it):

```python
"""In-process KV. The module name is kept to avoid touching 46 imports."""
from utils.local_kv import get_local_kv

async def get_redis_client():
    return get_local_kv()

async def connect_to_redis():
    return get_local_kv()

async def check_redis_health() -> bool:
    return True

async def close_redis_connection() -> None:
    return None
```

No `import redis`, no `redis.asyncio`, no connection params.

### D2. LocalKV hardening

Add or verify:

- `set(nx=True)` returns `None` on conflict (current behavior; matches Redis).
- `pipeline()` supports `get`, `set`, `incr`, `expire`, `ttl` (already).
- `scan_iter(match=...)` (already).
- `info("memory")`, `info("stats")` (already).
- Variadic `delete(*keys)` (already).
- Background purge of expired keys: currently expired keys are only removed when accessed. Add a sweep every N writes or a 60-second background task, so a long-running install does not grow unbounded.
- Optional max entries (e.g., 10k) with oldest-expiry eviction; cache TTLs already bound most keys.

### D3. Remove Redis configuration and dependencies

- Delete `redis_url`, `redis_session_db` from settings; remove `REDIS_URL` from `.env.local.example`, README, logs, tests.
- Remove `redis` from `requirements.in` and lockfile.
- Update `main.py` startup/shutdown logs: “Cache backend initialized (in-process)”.
- Rewrite `tests/test_utils/test_redis_client.py` as `test_local_kv.py` (TTL, nx, pipeline, scan, concurrent increments, purge).
- Remove `Redis` from CI env and docs.

### D4. Semantics to document

- In-process state is lost on restart: rate-limit counters, login lockouts, OAuth state, JWT revocation list, compute locks, and analysis caches.
- Logout revocation is therefore restart-scoped. For a single-user local app this is acceptable; sessions still expire by JWT TTL.
- Workflows interrupted by a restart are marked failed on startup (existing `_cleanup_orphaned_sessions`).
- Multiple uvicorn workers are not supported. Enforce/log `workers=1`.

If durable token revocation is ever required, store a `revoked_jti` table in SQLite. Do not reintroduce Redis.

---

## 8. Workstream E — Remove cloud-only machinery

### E1. Cloud Tasks

- Delete `utils/cloud_tasks.py`.
- In `api/workflow.py`, remove the `use_cloud_tasks` branch and always use the existing `BackgroundTasks` path.
- Remove `/api/v1/internal/workflow/execute` and the `X-CloudTasks-Secret` check.
- Remove `cloud_tasks_*` settings and `use_cloud_tasks`.
- Keep the current background-task failure handling, orphan cleanup, and WebSocket broadcasts unchanged.

### E2. Cloud Scheduler

- Remove `cloud_scheduler_secret` and the scheduler-auth branch in `api/admin.py`.
- Keep the maintenance-mode feature itself (it uses in-process KV and the admin API).
- Startup orphan cleanup already covers the scheduled cleanup job.

### E3. PostHog

- Keep `POSTHOG_ENABLED=false` as the default.
- Remove PostHog env vars from the default config/docs and from the CSP allowlist after the client snippet is confirmed inert when disabled.
- Do not touch the cookie-consent UI; it already returns early when disabled. Removing it is a frontend change, deferred.

### E4. Email, OAuth, Vertex

These stay as **optional code paths**, never setup requirements:

- Email verification already auto-disables; registration works with no SMTP.
- Password reset by email only works if SMTP is configured. Add a local recovery command so a self-hoster is never locked out:
  ```bash
  docker exec -it rolemule python scripts/reset_password.py you@example.com
  ```
- Google OAuth stays hidden when `GOOGLE_CLIENT_ID` is unset.
- Vertex stays off unless explicitly enabled.
- GCP error reporting (`utils/error_reporting.py`) stays no-op because the package is not installed and `ROLEMULE_MODE=local` skips it.

### E5. Tracing

`utils/tracing.py` is already a no-op when OTel packages are absent. Keep it, but do not add exporters to the default image.

---

## 9. Workstream F — Make the UI work offline

Right now `ui/base.html` loads:

- Bootstrap CSS + JS from `cdn.jsdelivr.net`;
- Outfit + JetBrains Mono from `fonts.googleapis.com` / `fonts.gstatic.com`;
- `interview-prep.html` repeats the Bootstrap CDN link.

With no internet, the app loses styling, fonts, and Bootstrap modals. This is the biggest “100% self-hosted” gap.

### F1. Vendor Bootstrap

- Copy `bootstrap.min.css` and `bootstrap.bundle.min.js` (5.3.x) into `ui/static/vendor/bootstrap/`.
- Reference them through `asset_url('vendor/bootstrap/...')`.
- Update `ui/base.html` and `ui/dashboard/interview-prep.html`.
- No markup, layout, or flow change.

### F2. Vendor fonts

- Add Outfit (300–800) and JetBrains Mono (400–600) `woff2` files under `ui/static/vendor/fonts/`.
- Add `@font-face` rules in a small CSS file (or `ui/static/css/base/fonts.css`).
- Remove the Google Fonts `<link>` and `preconnect` tags.
- Fallback stack remains, so a missing font file is cosmetic only.

### F3. Tighten CSP

In `main.py`, remove from CSP once assets are local:

- `https://cdn.jsdelivr.net`
- `https://fonts.googleapis.com`
- `https://fonts.gstatic.com`
- PostHog asset/connect hosts (after confirming disabled)

`script-src` becomes `'self' 'nonce-...'`; `style-src` becomes `'self' 'nonce-...'`; `font-src` becomes `'self'`.

### F4. Verify offline

- Browser devtools: no requests outside `localhost`.
- Disable network, hard refresh: landing, login, dashboard, application detail, settings, tools all render; Bootstrap modal (confirm delete) works.

---

## 10. Workstream G — One data directory, backups, logs

### G1. Layout

```
ROLEMULE_DATA_DIR (default ./data, Docker /app/data)
  rolemule.db
  secrets.json
  user_resumes/
  exports/
  logs/
  backups/
```

- `config/settings.py` derives DB URL, resume dir, log dir, backup dir from `ROLEMULE_DATA_DIR`.
- `main.py` creates subdirs on startup.
- Remove the separate `uploads/` and `generated/` volumes from Compose. They are either unused or belong under `data/`.

### G2. Backups

- `scripts/init_db.py` snapshots the DB before applying migrations (keep 3).
- Add `make backup` / `scripts/backup.sh`:
  ```bash
  docker run --rm -v rolemule-data:/data -v "$PWD":/backup alpine \
    tar czf /backup/rolemule-backup-$(date +%F).tgz -C /data .
  ```
- Restore = stop container, extract into volume, start.
- Document that `secrets.json` is in the backup; without it, stored AI keys cannot be decrypted.
- Optional: a “Download backup” button is a frontend change, deferred.

### G3. Logs

- `LOG_FILE_ENABLED=false` by default; console logs via `docker logs rolemule`.
- If enabled, write to `data/logs/`.
- Remove the `logs/` host volume.

### G4. Permissions

- Named volume inherits `/app/data` ownership from the image.
- For bind mounts on Linux, document `mkdir -p data && sudo chown 1000:1000 data`.
- `secrets.json` is `0600`.

---

## 11. Workstream H — CI, release, docs

### H1. CI changes for this plan

- Remove `asyncpg`, `redis`, `alembic`, Postgres/Redis service setup, and Redis env.
- Add a `selfhost-smoke` job:
  1. `docker build` the image;
  2. run it with **no env file** and a temp volume;
  3. wait for `/health`;
  4. assert `/` returns 200 and contains the local Bootstrap CSS link;
  5. assert logs do not contain “Redis”, “PostgreSQL”, or “SMTP not configured”;
  6. restart the container and assert data persists.
- Add `tests/test_utils/test_runtime_secrets.py`: env wins, generation persists, 0600, restart reuses.
- Add `tests/test_db_migrations.py`: fresh DB, existing DB, idempotent rerun, backup created.
- Keep the existing feature tests; do not delete tests just because infra changed.
- Coverage gate stays as-is for now; lowering it is a separate decision.

### H2. Release

- On tag, build and push multi-arch GHCR image.
- Attach `docker-compose.yml`, `README`, and checksums.
- `latest` points at the newest tag; no `main` auto-publish.

### H3. Docs

Rewrite the first 30 lines of `README.md`:

```bash
docker run -d --name rolemule -p 127.0.0.1:8000:8000 \
  -v rolemule-data:/app/data ghcr.io/eliornl/rolemule:latest
```

Then open `http://localhost:8000`.

Add `docs/SELF_HOSTING.md`:

- requirements (Docker only);
- install / update / stop / remove;
- backup / restore;
- data directory;
- LAN access and `ALLOWED_HOSTS`;
- Ollama for a fully local AI setup;
- password recovery without email;
- troubleshooting (port in use, volume permissions, logs, reset).
- explicit statement: “Redis, PostgreSQL, PostHog, SMTP, OAuth, Cloud Tasks are not required.”

Remove Postgres/Redis/PostHog sections from the main README and env table. Keep the CLI/extension/tools docs; just stop making them install prerequisites.

---

## 12. Execution order and effort

| Phase | Work | Days | Why first |
|---|---|---|---|
| 1 | A + B: auto-secrets, local defaults, one-command Docker, offline image, `.dockerignore` | 2–3 | Removes the install blockers; user-visible immediately |
| 2 | C: SQLite-only + PRAGMAs + migration runner + remove Alembic/asyncpg | 1–2 | Data layer becomes one supported path |
| 3 | D: remove Redis package/path + harden LocalKV | 1–2 | Removes the last service dependency |
| 4 | E: remove Cloud Tasks/Scheduler + local password reset | 1 | Removes cloud-only code |
| 5 | F: vendor Bootstrap/fonts + tighten CSP | 1 | Makes the UI truly offline |
| 6 | G + H: data dir, backups, CI smoke, release, docs | 2 | Makes upgrades/support sustainable |

Total: **~8–11 focused days**. After Phase 1, the product already runs with one command and no `.env`.

---

## 13. Acceptance test script

Add `scripts/selfhost_smoke.sh`:

```bash
set -euo pipefail
IMG=${1:-ghcr.io/eliornl/rolemule:latest}
NAME=rolemule-smoke-$$
VOL=rolemule-smoke-$$

cleanup() { docker rm -f "$NAME" >/dev/null 2>&1 || true; docker volume rm "$VOL" >/dev/null 2>&1 || true; }
trap cleanup EXIT

docker volume create "$VOL" >/dev/null
docker run -d --name "$NAME" -p 127.0.0.1:18000:8000 -v "$VOL":/app/data "$IMG" >/dev/null

for i in $(seq 1 60); do
  curl -fsS http://127.0.0.1:18000/health >/dev/null && break
  sleep 1
done

curl -fsS http://127.0.0.1:18000/ | grep -q "vendor/bootstrap"
curl -fsS http://127.0.0.1:18000/ | grep -q "fonts.googleapis" && exit 1 || true
! docker logs "$NAME" 2>&1 | grep -qiE "redis|postgres|smtp not configured"

docker restart "$NAME" >/dev/null
for i in $(seq 1 60); do
  curl -fsS http://127.0.0.1:18000/health >/dev/null && break
  sleep 1
done
echo "self-host smoke OK"
```

---

## 14. Risks and decisions

| Risk | Mitigation |
|---|---|
| Auto-secrets generated in a read-only filesystem | Fail with a clear “mount a writable volume at /app/data” message. |
| User loses `data/secrets.json` | Document that it is part of the backup; stored AI keys must be re-entered otherwise. |
| SQLite “database is locked” under workflow + UI load | WAL, `busy_timeout=5000`, short transactions, one worker. |
| Multiple containers on one volume | Document single-instance; add a startup lock file or warning. |
| Removing LibreOffice changes ODT layout | The odfpy HTML→ODT fallback already exists; test `Download CV` in both `.odt` and `.docx`. |
| Removing Postgres breaks an existing install | Never-prod assumption; provide a clear error and a one-time export script, not a second runtime. |
| In-memory KV loses lockouts/revocations on restart | Accept for local single-user; document; SQLite table if ever needed. |
| Offline fonts change metrics slightly | Vendor the exact same families/weights; visual check on landing/dashboard. |
| Existing `.env` users | Env values still win; nothing is removed from the loader. |
| Docker volume permissions on Linux bind mounts | Named volume default; document `chown 1000:1000` for bind mounts. |

### Decisions needed

1. **Docker only, or keep native as an equal path?** Recommendation: Docker primary; native stays for contributors.
2. **Remove Postgres support entirely, or keep it as an unsupported escape hatch?** Recommendation: remove; SQLite-only.
3. **Keep `utils/redis_client.py` as a named shim, or rename to `utils/kv.py` and touch 46 imports?** Recommendation: shim now, rename later.
4. **Keep Alembic for future schema changes, or use the `user_version` runner?** Recommendation: `user_version` runner + auto-backup.
5. **Vendor Bootstrap/fonts (changes asset URLs only), or accept CDN dependency?** Recommendation: vendor; otherwise “offline self-host” is false.

---

## 15. Explicit non-goals for this plan

- No UI redesign, tab removal, or flow change.
- No agent/prompt behavior changes.
- No feature removal (mock interview, outreach, tools, CV optimizer, CLI, extension all stay).
- No LangGraph rewrite.
- No database schema redesign.
- No coverage-gate reduction.
- No HTTPS/reverse-proxy setup; local mode is HTTP on loopback.

Those are valid future work, but they belong to the product-scope proposal in `docs/ARCHITECTURE_SIMPLIFICATION.md`, not this infra pass.

---

## Appendix A — Environment variable diff

**Removed from the required path:** `REDIS_URL`, `REDIS_SESSION_DB`, `CLOUD_TASKS_*`, `CLOUD_SCHEDULER_SECRET`, `DATABASE_URL` (optional override only), `BASE_URL`, `ALLOWED_HOSTS`, `CORS_ORIGINS`, `DEBUG`, `TESTING`, `DISABLE_EMAIL_VERIFICATION`, `POSTHOG_*`, `SMTP_*`, `GOOGLE_CLIENT_*`, `USE_VERTEX_AI`.

**Kept as optional overrides:** `JWT_SECRET`, `ENCRYPTION_KEY`, `ROLEMULE_DATA_DIR`, `ROLEMULE_MODE`, `GEMINI_API_KEY`, `GEMINI_MODEL`, `OPENAI_API_KEY`, `OPENAI_MODEL`, `ANTHROPIC_API_KEY`, `ANTHROPIC_MODEL`, `OLLAMA_BASE_URL`, `OLLAMA_MODEL`, `ALLOWED_HOSTS` (LAN), `LOG_LEVEL`.

**Auto-created:** `data/secrets.json` (`JWT_SECRET`, `ENCRYPTION_KEY`), `data/rolemule.db`.

## Appendix B — File checklist

Delete:

- `alembic/`, `alembic.ini`
- `utils/cloud_tasks.py`
- `scripts/run_alembic.py`
- Redis/Postgres sections in `.env.local.example`
- `libpq*`, `libreoffice-writer`, `fonts-liberation` from `Dockerfile`
- `asyncpg`, `redis`, `alembic` from `requirements.in` / lockfile

Add:

- `utils/runtime_secrets.py`
- `scripts/init_db.py`
- `scripts/backup.sh`
- `scripts/reset_password.py`
- `scripts/selfhost_smoke.sh`
- `docs/SELF_HOSTING.md`
- `.github/workflows/release.yml`
- `ui/static/vendor/bootstrap/`
- `ui/static/vendor/fonts/`
- `docker-compose.build.yml`

Modify:

- `config/settings.py` — auto-secrets, local defaults, SQLite-only, remove cloud/Redis settings
- `utils/database.py` — SQLite PRAGMAs, no Postgres kwargs
- `models/database.py` — JSON only, SQLite partial indexes
- `utils/redis_client.py` — LocalKV shim
- `utils/local_kv.py` — purge/limits, tests
- `main.py` — lifespan cleanup, CSP local-only, deployment mode
- `api/workflow.py` — background tasks only, remove internal Cloud Tasks endpoint
- `api/admin.py` — remove scheduler secret path
- `docker-compose.yml`, `Dockerfile`, `docker-entrypoint.sh`, `.dockerignore`
- `Makefile`, `Justfile`, `README.md`, `.env.local.example`
- `ui/base.html`, `ui/dashboard/interview-prep.html` (asset URLs only)
- `tests/test_utils/test_redis_client.py` → LocalKV tests
- `tests/test_api/conftest.py`, `tests/test_utils/test_settings.py` for auto-secrets
