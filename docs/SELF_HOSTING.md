# Self-hosting RoleMule

RoleMule runs as **one Docker container, one volume, one port**. That is all
you need to install.

> Redis, PostgreSQL, SMTP, Google OAuth, and Cloud Tasks are **not part of
> the self-hosted build** (removed, not just disabled). There is one
> SQLite database file and an in-process cache. The only optional outbound
> connection is the AI provider you pick in **Settings → AI Setup** (one of
> eight cloud providers, or a local Ollama — nine providers in total;
> Ollama needs no account and no key).
> Accounts are local email+password only: multiple people can each create
> an account from the same machine/install, with no email verification,
> no OAuth, and no admin roles (maintenance mode/metrics are available to any
> signed-in user — treat every account as operator-trusted).

No `.env` file, no `make`, no Python, and no Node.js are needed on the host.

## Requirements

- [Docker](https://docs.docker.com/get-docker/) (Docker Desktop on macOS/Windows)

## Install

With the published image (no clone needed):

```bash
docker run -d --name rolemule \
  -p 127.0.0.1:8000:8000 \
  -v rolemule-data:/app/data \
  ghcr.io/eliornl/rolemule:latest
```

Or with Compose (the repo includes `docker-compose.yml`):

```bash
docker compose up -d
```

Then open <http://localhost:8000>, register an account, complete your
profile, and add an AI provider key in **Settings → AI Setup** — or select
**Ollama** for a fully local setup.

With Compose, Ollama can run as the optional bundled service:
`docker compose --profile ollama up -d`, then set
`OLLAMA_BASE_URL=http://ollama:11434` in the `rolemule` container
environment (the default `127.0.0.1:11434` points inside the RoleMule
container, not at a host Ollama — see `docker-compose.yml`).

On first start RoleMule creates, inside the data volume:

- `rolemule.db` — the SQLite database
- `secrets.json` — auto-generated login/encryption secrets (mode `0600`)
- `user_resumes/`, `backups/`, `logs/` (logs only if file logging is enabled)

There is nothing to configure in a file. Optional overrides (LAN host,
provider keys) are documented in [`.env.local.example`](../.env.local.example).

## Install with Python (pipx / uvx)

No Docker and no Node — only Python 3.11+:

```bash
uvx rolemule serve                          # ephemeral, nothing installed
# or persistent:
pipx install rolemule && rolemule serve
```

Same behaviour as Docker: one process, data in `./data` (override with `--data-dir` or `ROLEMULE_DATA_DIR`), http://127.0.0.1:8000. Options: `rolemule serve --help` (`--host`, `--port`, `--data-dir`). Update with `pipx upgrade rolemule` — schema upgrades apply on startup, with a pre-upgrade backup in `data/backups/`.

The Chrome extension is not in the Python package — clone the repo (or download the `extension/` folder) and load it unpacked as described in the README.

## Update

```bash
docker compose pull && docker compose up -d    # Compose
# or (plain docker run): pull, remove the old container, re-run it with the same flags from Install above
```

Upgrades are automatic: on startup the container applies any schema steps
the database has not seen yet (`scripts/init_db.py`). Before applying steps
it copies the database to `data/backups/` (keeps the 3 most recent).

## Stop / remove

```bash
docker compose down          # stop; data volume is kept
docker compose down -v         # stop AND delete all data (full reset)
```

## Backup & restore

Back up the whole data directory — database, `secrets.json`, and resumes:

```bash
# Native checkout:
make backup
# → data/backups/rolemule-backup-<timestamp>.tar.gz

# Docker (no checkout):
docker run --rm -v rolemule-data:/data -v "$PWD":/backup alpine \
  tar czf /backup/rolemule-backup-$(date +%F).tgz -C /data .
```

> ⚠️ `secrets.json` is part of the backup on purpose. Without it, your stored
> AI provider keys cannot be decrypted and must be re-entered in Settings.

Backups snapshot each SQLite file through the SQLite backup API (consistent
even while the server runs), include `checkpoints.db`, keep the newest 10
archives, and record a `backup-manifest.json` inside the tarball.

Restore = stop the server/container first, then:

```bash
# Native checkout (Docker: run inside the container or mount the data dir):
python scripts/restore_backup.py data/backups/rolemule-backup-<timestamp>.tar.gz --force
```

The restore verifies every database in the archive (`integrity_check`),
snapshots the current data directory to `data/backups/pre-restore-<timestamp>/`
before replacing anything, and refuses unsafe archives. Manual equivalent:
stop the container, extract the tarball into the `rolemule-data` volume
(or replace `./data`), start again.

## Data directory

```
ROLEMULE_DATA_DIR   (default ./data locally, /app/data in Docker)
  rolemule.db       SQLite database (WAL mode)
  checkpoints.db    workflow checkpoints (LangGraph)
  secrets.json      auto-generated secrets — back this up!
  user_resumes/     uploaded resumes
  logs/             only when LOG_FILE_ENABLED=true (console logs otherwise: docker logs rolemule)
  backups/          automatic pre-upgrade database snapshots
```

Run exactly **one** container against a data directory. RoleMule is a
single-process app (one uvicorn worker); the in-process cache, rate limits,
and workflow locks do not survive a restart, and two containers sharing one
volume are not supported.

## Access from your LAN / a server

By default the port is published on loopback only (`127.0.0.1:8000`).

- **LAN:** change the port mapping to `8000:8000` and set
  `ALLOWED_HOSTS=localhost,127.0.0.1,<your-machine-LAN-IP>` in the container
  environment.
- **Server:** put the container behind an HTTPS reverse proxy if you
  expose it beyond your LAN. There is no server mode and no HSTS — local
  mode serves plain HTTP on loopback/LAN.

## Forgot your password (operator-run — there is no email)

There is no email-based password reset in this build. The instance
operator resets any account directly from the host:

```bash
docker exec -it rolemule python scripts/reset_password.py you@example.com
```

## Native install (contributors / no Docker)

```bash
git clone https://github.com/eliornl/rolemule.git && cd rolemule
make setup && make start-local    # → http://127.0.0.1:8000
```

Same zero-config behaviour; all data lands in `./data`.

## Troubleshooting

| Symptom | Fix |
|---|---|
| Port already in use | Stop the other process, or map a different host port: `-p 127.0.0.1:8080:8000`. |
| Container exits immediately | `docker logs rolemule` — usually a read-only or wrongly-owned data volume (see below). |
| `exec /app/docker-entrypoint.sh: no such file or directory` (Windows clone) | CRLF line endings in the script broke its shebang. Fixed in current builds (`.gitattributes` pins `*.sh` to LF; the Dockerfile strips CR) — rebuild with `docker compose build --no-cache app`, or convert the file to LF and rebuild. `just start` in PowerShell needs no Git Bash. |
| Bind-mount permission errors on Linux | Use the named volume (default), or `mkdir -p data && sudo chown 1000:1000 data` for a `./data` bind mount. |
| "Database schema version X is newer than this build" | Your data was written by a newer RoleMule. Update the image (`docker compose pull`) instead of downgrading. |
| Lost `secrets.json` | Restore it from backup, or accept re-entering AI keys in Settings (logins also reset). |
| Workflows marked failed after a restart | Expected: sessions orphaned by a restart (>2h in `initialized`/`in_progress`) are marked `failed` on cleanup, but stay resumable from their last checkpoint for 7 days (`POST /api/v1/workflow/resume-failed/{id}`, CLI `workflow resume`). After that window, start a new application. |
| Page loads without styling | You are likely on an old cached page — hard-refresh. All assets (Bootstrap, fonts) are served locally; no internet is needed. |
