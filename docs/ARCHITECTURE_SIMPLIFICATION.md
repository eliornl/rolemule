# RoleMule — Architecture Simplification Proposal

> **Scope note:** this document is a **future product-scope proposal** (it removes features and UI tabs). The current effort is **infra-only**: every feature, tab, and flow stays. For the shipped self-hosted build, see [`SELF_HOSTING.md`](SELF_HOSTING.md).

**Status:** proposal only — no code changes in this document. **Shipped since this was written (3.0.0):** local email+password accounts only (Google OAuth, SMTP/email verification/reset, admin role, server mode, and legacy `/api/*` mounts removed; schema v6) — the rows below marked accordingly no longer describe the tree. LangGraph is kept per the §6 decision.
**Goal:** make RoleMule something a non-technical person can run and understand in under five minutes, without giving up the core product: *paste a job, understand your fit, get tailored application documents, track the application.*

---

## 1. Where the complexity actually is

The infrastructure layer has already been simplified (SQLite-only, in-process LocalKV, PostHog off by default, single container). The remaining complexity is **product surface area and the plumbing every feature drags with it**.

Measurements from the current tree (2026-12):

| Area | Current |
|---|---|
| Python application code | ~51,000 LOC |
| Python tests | ~68,100 LOC, 191 test files |
| Playwright suite | see [`e2e/README.md`](../e2e/README.md) (counts rot) |
| TypeScript frontend | ~20,000 LOC |
| API handlers | `/api/v1` only (legacy `/api` removed in 3.0.0) |
| Database tables | 9 (incl. `revoked_tokens` + `login_lockouts` from schema v5/v6) |
| Alembic migrations | 0 (removed; `models/schema_version.py`, `CURRENT_VERSION` 6) |
| Pinned Python packages | 77 (26 direct) |
| Agent modules | 16 (5 core + 4 standalone features + 6 tools + 1 internal evaluator) |
| Application detail page | 10 tabs, 5,303-line template |
| Cache module | 1,867 LOC with per-feature helpers |
| Auth API | password login, PAT, lockout (DB-backed), refresh (OAuth/email removed in 3.0.0) |

Every optional feature is not "one more agent". It is a multiplicative stack:

```
feature = API router + agent + prompt schema + cache helpers + DB column
        + WebSocket events + UI tab + settings + rate limit + tests + docs
```

That is why the app feels heavy even after Redis and Postgres are gone.

The deployment path is also still a developer path:

```
install Docker -> docker run (one command, no clone, no .env)
-> open http://localhost:8000 -> create account -> complete profile
-> pick provider -> paste key -> finally analyze a job
```

---

## 2. Target in one sentence

> **One container, one SQLite file, one AI key. Paste a job, get your fit, get a cover letter and CV notes, track the application.**

Everything that does not serve that loop is either deleted or moved to a separate optional package.

### Non-goals for the core

- No Redis, PostgreSQL, PostHog, SMTP, Google OAuth, Cloud Tasks, Cloud Scheduler.
- No LangGraph, LangChain, LangSmith, checkpointing. *(Superseded: LangGraph kept and modernized — see §6 decision.)*
- No WebSocket layer.
- No LibreOffice/ODT export.
- No Node or `make` required to run the product.
- No CLI, Chrome form-autofill, mock interview, hiring outreach, or career-tools suite in the core repo.
- No "funnel analytics", onboarding tours, or cookie-consent flows.

---

## 3. Target architecture

```
Browser (server-rendered Jinja + small TypeScript bundles)
        |
        v
FastAPI (single uvicorn worker)
  |-- auth: local mode (default) or password login (server mode)
  |-- /api/applications, /api/profile, /api/settings
  |-- pipeline runner (asyncio + BackgroundTasks)
  |       |-- job analyzer
  |       |-- fit scorer
  |       |-- company research
  |       |-- CV advisor
  |       `-- cover letter writer
  |-- LLM adapter: Gemini | OpenAI-compatible (OpenAI/Ollama) | Anthropic
  `-- SQLite (WAL) + ./data files
```

No service mesh. No queues. No cache server. The database is the queue and the state store.

### Proposed module layout

```
rolemule/
  app.py                 # create_app, lifespan, middleware (~250 LOC)
  config.py              # Settings + auto-generated secrets (~200 LOC)
  db.py                  # engine, session, pragmas, create_all (~150 LOC)
  models.py              # 4 core tables (~250 LOC)
  auth.py                # local user + password login (~300 LOC)
  pipeline.py            # 5 steps, retries, status transitions (~350 LOC)
  llm.py                 # 3 adapters + JSON repair (~500 LOC)
  agents/                # 5 prompt modules, pure functions (~1,200 LOC)
  services/
    resume.py            # PDF/DOCX/TXT parsing (~300 LOC)
    documents.py         # DOCX/PDF export (~250 LOC)
    backup.py            # export/import data dir (~100 LOC)
  api/
    applications.py      # ~10 endpoints
    profile.py           # ~4 endpoints
    settings.py          # ~4 endpoints
    extension.py         # optional job-capture endpoint
  web/                   # templates + static/dist
```

Target: **~5,000–7,000 LOC of application code**, down from ~51,000.

---

## 4. Runtime and deployment

### Two modes, one codebase

| | `local` (default) | `server` |
|---|---|---|
| Bind | `127.0.0.1:8000` | `0.0.0.0:8000` behind a proxy |
| Login | none — implicit single user | email + password |
| User management | none | create/reset via admin CLI or env |
| Email | none | none (no SMTP in core) |
| OAuth | none | none |
| Password recovery | n/a | local admin command / one-time env token |
| Rate limits | off | login + write endpoints only |

Local mode is the big UX unlock. It removes login, registration, verification, password reset, OAuth, PATs, lockout, and session revocation from the default path. Authentication stays available for people who expose the app.

### First run

1. Create `./data` (or `/data` in Docker).
2. Generate `JWT_SECRET` and `ENCRYPTION_KEY` into `data/config.json` — no `.env` editing.
3. Create SQLite schema automatically.
4. Open `http://127.0.0.1:8000/setup`.
5. Ask for: display name (optional), AI provider, API key (or Ollama URL).
6. Done.

`.env` becomes an optional override file, not a prerequisite.

Local mode is still protected: the server binds to loopback, and the optional extension uses a generated local API token. Arbitrary websites cannot drive the pipeline.

### Three supported install paths

```bash
# 1. prebuilt image (recommended)
docker run -d --name rolemule -p 127.0.0.1:8000:8000 \
  -v rolemule-data:/data ghcr.io/eliornl/rolemule:latest

# 2. Python users
uvx rolemule start        # or: pipx install rolemule && rolemule start

# 3. compose, 8 lines, no env_file
docker compose up -d
```

`make`/`just` stay as developer conveniences, never as the documented user path.

### Dockerfile

- 2 stages: frontend build + Python runtime.
- No `libpq`, `libpq-dev`, `libreoffice`, `fonts-liberation`, `curl` in the final image.
- Use `uv` for dependency installation and a lockfile.
- Ship prebuilt frontend assets in the wheel and image.
- Multi-arch (`amd64`, `arm64`), publish to GHCR.
- Healthcheck against `/health`.

---

## 5. Data model

### What is wrong with the current model

`WorkflowSession` is a god-row:

- 14 JSON columns, including `user_data` (a full profile snapshot per run) and the job text.
- It is 1:1 with `JobApplication` in practice, but joined through `session_id`.
- Agent bookkeeping (`agent_status`, phase, timings) duplicates information already implied by a status (completed/failed agent lists are already derived in `to_dict()`, not stored).
- `match_score` is already derived from `profile_matching` (no stored column) — but the score is still one opaque LLM number.
- Four columns exist only for optional features (`cv_optimization`, `mock_interview`, `hiring_outreach`, `interview_prep`).

The schema is not the main complexity, but merging sessions into applications removes an entire concept from the API, UI, CLI, and tests.

### Target schema (4 core tables + 1 optional)

```sql
users (
  id TEXT PRIMARY KEY,
  email TEXT UNIQUE,
  password_hash TEXT,              -- NULL in local mode
  full_name TEXT,
  is_admin INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  last_login TEXT
)

profiles (
  user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  data TEXT NOT NULL,              -- JSON: contact, experience, education, skills, preferences
  updated_at TEXT NOT NULL
)

resumes (
  user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  filename TEXT NOT NULL,
  mime_type TEXT NOT NULL,
  byte_size INTEGER NOT NULL,
  sha256 TEXT,
  storage_path TEXT NOT NULL,      -- relative to data/
  created_at TEXT NOT NULL
)

applications (
  id TEXT PRIMARY KEY,             -- the old session_id is gone; this is the only ID
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  status TEXT NOT NULL,            -- draft|analyzing|needs_review|generating|ready|applied|interviewing|offer|rejected|failed
  source TEXT NOT NULL,            -- manual|file|extension
  job_title TEXT,
  company_name TEXT,
  job_url TEXT,                    -- metadata only; never an input method
  job_text TEXT NOT NULL,
  match_score REAL,
  analysis TEXT,                   -- JSON, job analyzer output
  research TEXT,                   -- JSON, company research output
  fit TEXT,                        -- JSON, structured requirement evidence + component scores
  cv_advice TEXT,                  -- JSON, bullet-level rewrites
  cover_letter TEXT,
  interview_prep TEXT,             -- JSON, on demand
  error TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  applied_at TEXT,
  archived_at TEXT
)

-- optional, only if restart recovery is wanted:
jobs (
  id TEXT PRIMARY KEY,
  application_id TEXT NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
  status TEXT NOT NULL,
  error TEXT,
  created_at TEXT NOT NULL,
  started_at TEXT,
  finished_at TEXT
)

settings (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL)
-- ai_provider, ai_model, encrypted API key, onboarding_complete
```

Indexes:

```sql
CREATE INDEX ix_applications_user_status ON applications(user_id, status);
CREATE INDEX ix_applications_user_created ON applications(user_id, created_at DESC);
CREATE UNIQUE INDEX uq_applications_active
  ON applications(user_id, lower(company_name), lower(job_title))
  WHERE archived_at IS NULL AND company_name IS NOT NULL AND job_title IS NOT NULL;
```

### Key simplifications

- **Session and application are one row.** `session_id` disappears from the API; the application ID is the workflow ID.
- **Status is one enum plus `error`.** Delete `agent_status`, `completed_agents`, `failed_agents`, phase, and timing JSON. If step-level progress is needed, derive it from status.
- **One profile JSON blob.** Profile sections are edited as a whole and read as a whole; no benefit to 12 columns.
- **One resume row.** Metadata and path, no separate asset abstraction.
- **No content fingerprint.** A normalized unique index plus a friendly "already added" check is enough for one user.
- **No per-run profile snapshot.** The profile is read at run time; generated outputs remain on the application.
- **Settings table instead of more env vars.** Provider/model/key/onboarding live in the DB, encrypted.

### Migration

Two options:

1. **Recommended for a small user base:** fresh schema + a one-time `rolemule import-v1` command that reads the old SQLite file and writes the new one, joining `job_applications` to `workflow_sessions` on `session_id`. Keep the old file untouched as a backup.
2. If preserving every row is mandatory: Alembic data migration that backfills `applications` from the join, then drops the old tables. More work, more risk, same end state.

Going forward: `create_all` for fresh installs + a tiny `PRAGMA user_version` migration list for additive changes. Alembic can be removed unless the project expects many long-lived deployments.

---

## 6. Workflow: delete LangGraph

> **Decision (2026-12-13): KEEP LangGraph — modernize in place.** The workflow orchestration was rebuilt on current LangGraph 1.3.x patterns (single graph, `interrupt()` gate + deferred-documents pause, SQLite checkpointer, context-carried BYOK, partial-update nodes with reducers, real parallel fan-out). This section is retained as the analysis that led to the audit; the deletion recommendation is superseded. Revisit only if the pipeline grows cycles/loops LangGraph can't express cleanly.

### What the graph actually does

`workflows/job_application_workflow.py` builds 5 nodes:

```
job_analyzer -> profile_matching -> gate -> company_research
                                              |
                            resume_advisor + cover_letter_writer (parallel)
```

There is one conditional gate and one fan-out. There are no cycles, no checkpointing, no `interrupt()`, no time travel. State is persisted manually to `workflow_sessions`. "Resume after gate" is a second compiled graph (`continuation_workflow`).

LangGraph is not buying anything here. It costs:

- ~2,200 LOC (`job_application_workflow.py` (1,536) + `state_schema.py` (660))
- 8 transitive packages (`langgraph`, `langgraph-checkpoint`, `langgraph-prebuilt`, `langgraph-sdk`, `langchain-core`, `langchain-protocol`, `langsmith`, plus utilities)
- a 660-line `state_schema.py` of TypedDict channels and dataclasses that must be kept in sync
- indirection that makes a linear pipeline harder to read and debug

### Replacement

```python
async def run_application(application_id: str) -> None:
    app = await repo.get(application_id)
    profile = await repo.get_profile(app.user_id)

    await repo.set_status(app.id, "analyzing")
    analysis = await analyze_job(app.job_text, profile)
    await repo.save_analysis(app.id, analysis)

    fit = await score_fit(analysis, profile)
    await repo.save_fit(app.id, fit)

    if fit.overall < threshold:
        await repo.set_status(app.id, "needs_review")
        return

    await repo.set_status(app.id, "generating")
    research, cv, letter = await asyncio.gather(
        research_company(analysis),
        advise_cv(analysis, fit, profile),
        write_cover_letter(analysis, fit, profile),
    )
    await repo.save_outputs(app.id, research=research, cv=cv, letter=letter)
    await repo.set_status(app.id, "ready")
```

That is the whole orchestrator. Retry is `POST /applications/{id}/retry`, which re-runs from the first missing output. Failure marks the application `failed` with one error string. Startup marks `analyzing`/`generating` rows as `failed` ("interrupted — retry").

### Fit score: compute, don't hallucinate

Current: the LLM returns a single overall score. It is inconsistent between runs and impossible to test.

Target: the LLM extracts evidence per requirement; code computes the score.

```json
{
  "requirements": [
    {"text": "5+ years Python", "type": "must_have", "met": true, "evidence": "6 years at ..."},
    {"text": "Kubernetes", "type": "nice_to_have", "met": false, "evidence": "no mention"}
  ],
  "deal_breakers": [],
  "preference_matches": {"remote": true, "salary": "unknown"}
}
```

```python
score = (
    0.50 * weighted_ratio(requirements, "must_have")
  + 0.25 * weighted_ratio(requirements, "nice_to_have")
  + 0.15 * preference_ratio(preferences)
  + 0.10 * deal_breaker_ratio(deal_breakers)
)
```

Store component scores. The UI can explain *why* the score is 72%. Tests can assert the arithmetic with a fake LLM. Cost and variance go down because the model no longer has to be a calculator.

### Progress transport: polling, not WebSockets

The dashboard and interview-prep client already have polling fallbacks. The only true streaming feature is the mock interview. If mock interview is removed, the WebSocket layer can go:

- delete `api/websocket.py` (1,063 LOC)
- delete 15 broadcast helpers
- delete WS token-in-query auth exception
- delete WS client stores/filters/tests
- dashboard polls `GET /applications?status=processing` every 2 seconds while any row is active

For a single-user local app, polling is simpler and has no reconnect/backpressure/auth edge cases.

### Caching and rate limiting

- Replace 1,867-line `utils/cache.py` with:
  - one `analysis_cache(key_hash, value, expires_at)` table, or no cache at all;
  - an in-memory login-attempt counter for server mode;
  - no per-feature generating/running flags — status columns replace them.
- Rate limits are a server-mode concern. Local mode: none.

---

## 7. LLM layer

Keep three adapters, collapse the plumbing:

| Adapter | Covers |
|---|---|
| `GeminiAdapter` | Google AI Studio / Vertex |
| `OpenAICompatibleAdapter` | OpenAI, Ollama, OpenRouter, LM Studio |
| `AnthropicAdapter` | Anthropic (optional extra) |

Target: one `generate_json(schema, prompt)` and one `generate_text(prompt)` per adapter, ~500 LOC total. Current `utils/llm/` is ~5,100 LOC plus ~320 LOC of context/parsing helpers (facade, context, preferences).

Rules:

- Pydantic schema per agent output; one repair retry; then fail the step.
- No streaming. Documents are generated in one call and stored.
- Token budgets: job text 20k chars, profile 8k, output 4k. Truncate deterministically.
- Prompt templates are Python constants, versioned in git. No prompt database, no LangChain prompt objects.
- Provider key precedence: user key (if configured) -> server key -> Ollama local. In local mode, the setup wizard stores one key.
- No per-user model allowlists in the core; a provider + model string is enough. Validate against a small static list.

---

## 8. HTTP and API surface

Target: **~18 endpoints**, down from 94 handlers exposed twice.

```
GET    /                              dashboard
GET    /setup                         first-run wizard
POST   /api/setup                     save name/provider/key
POST   /api/auth/login                server mode only
POST   /api/auth/logout               server mode only
GET    /api/profile
PATCH  /api/profile
POST   /api/profile/resume            upload + parse
DELETE /api/profile/resume
GET    /api/settings
PATCH  /api/settings/ai
POST   /api/settings/ai/test
GET    /api/applications
POST   /api/applications              text or file
GET    /api/applications/{id}
PATCH  /api/applications/{id}         status/notes
DELETE /api/applications/{id}
POST   /api/applications/{id}/retry
POST   /api/applications/{id}/continue
POST   /api/applications/{id}/cover-letter
POST   /api/applications/{id}/interview-prep
GET    /api/applications/{id}/export/{kind}
POST   /api/extension/ingest          optional
GET    /health
```

Delete:

- all legacy `/api/*` mounts (keep `/api/v1` only, or drop versioning entirely for a local app);
- admin router and cache stats;
- OAuth, verify-email, resend, forgot/reset password, refresh token, link/unlink Google;
- PAT endpoints unless the CLI stays;
- mock interview, hiring outreach, CV optimizer, tools routers;
- extension autofill router (keep only job capture).

---

## 9. UX surface

### Application detail: 10 tabs -> 3

| Tab | Contains |
|---|---|
| **Overview** | job summary, fit score + why, strengths/gaps, strategy, company research |
| **Documents** | cover letter, CV bullet rewrites, copy + DOCX/PDF export |
| **Interview** | on-demand prep guide (questions, STAR outlines, process notes) |

Remove: Optimize CV, Mock Session, Outreach, and the `resume` sub-tabs (merge into Documents). Delete the associated 5,303-line template and split it into three partials of ~250–400 lines each.

### Other screens

- **Dashboard:** one table (company, role, score, status, date), search, status filter. Remove funnel stats, score charts, and the separate processing poller.
- **New application:** one screen with a textarea and a file drop zone. URL is optional metadata, not an input mode.
- **Profile:** one page with collapsible sections. Remove completion percentage, sync scripts, and the multi-step wizard feel.
- **Settings:** AI provider/key/model, data backup/export, about. Remove account/security/OAuth/analytics tabs.
- **Global:** no cookie banner, no onboarding tour, no navbar notification WebSocket. Remove PostHog and its consent manager entirely.
- **Marketing site:** move `site/` to a separate repo or leave it out of the app image.

### Frontend build

Collapse the dual pipeline:

- Vite builds TypeScript **and** imports CSS; content hashing and manifest come from Vite.
- Delete `ui/build.mjs`, the esbuild dependency, the manifest merge, and the legacy static JS path.
- One `npm run build`, one output directory, one `asset_url()` implementation.

---

## 10. Feature disposition

| Feature | Decision | Reason |
|---|---|---|
| 5-agent core pipeline | **Keep** | The product. |
| Application tracker | **Keep** | The retention loop. |
| Profile + resume parsing | **Keep** | Required for tailoring. |
| Cover letter + CV advice | **Keep** | Core outputs. |
| Interview prep (static) | **Keep** | One call, high value, one tab. |
| CV optimizer loop | **Replace** | One-call CV rewrite + DOCX export; drop the hiring-manager/reviser loop, iteration events, and cache flags. |
| Mock interview | **Remove** | WebSocket + TTS/STT + scoring + sessions; ~3,500 LOC core + ~2,600 LOC tests; low self-host value. |
| Hiring outreach | **Remove** | Web grounding, contact guessing, compliance risk; ~1,200 LOC + ~2,000 LOC tests. |
| 6 career tools | **Remove from core** | Six agents, six endpoints, a 1,772-line page, ~5,800 LOC tests. Move to a separate "recipes" repo or prompt pack. |
| Chrome extension | **Keep capture only** | Delete form autofill: 1,716 LOC backend + 9,607 LOC tests. Capture is one endpoint. |
| CLI | **Move out of core** | 364 tests + PAT/auth surface. Keep the HTTP API stable; ship CLI as a separate package/repo. |
| Google OAuth | **Remove** | Optional in practice; large auth surface. |
| Email verification/reset | **Remove** | No SMTP in core; local mode needs neither. |
| PATs | **Remove with CLI** | Or one token endpoint if CLI stays. |
| Admin panel | **Remove** | Single-user local app. |
| PostHog + consent | **Remove** | No analytics by default, so no consent flow. |
| Funnel stats | **Remove** | SaaS vanity. |
| Legacy `/api` mounts | **Remove** | No external clients need them after CLI/extension split. |
| LangGraph | **Keep** (decided 2026-12-13) | Modernized in place; see §6. |
| Redis / cache.py | **Removed** | In-process LocalKV now; see §6. |
| PostgreSQL / asyncpg / JSONB | **Removed from supported surface** | SQLite only; keep SQLAlchemy so a future fork can add Postgres. |
| Alembic | **Removed** | `create_all` + `user_version` (`models/schema_version.py`) for fresh installs and upgrades. |
| LibreOffice / ODT | **Removed from image** | Built-in ODT exporter (odfpy) is the usual path; DOCX is the fallback. |
| `site/` + pages workflow + clone-stats | **Move out / delete** | Not part of the product runtime. |

Expected result: ~10,000 LOC of feature code and ~40,000 LOC of tests removed before the core rewrite even starts.

---

## 11. Dependencies and image

### Python

Remove: `langgraph`, `langgraph-*`, `langchain-*`, `langsmith`, `asyncpg`, `redis`, `odfpy`, plus their transitive load.

Keep: FastAPI, Starlette, Jinja2, Uvicorn, Pydantic, SQLAlchemy, aiosqlite, Alembic (only if data migration needs it), PyJWT, passlib/bcrypt, cryptography, httpx, google-genai, python-docx, PyMuPDF, python-multipart, pydantic-settings, tenacity, beautifulsoup4, bleach.

Target: **~40 pinned packages**, one lockfile (`uv.lock`), one Python version.

### Frontend

Remove: esbuild, legacy `build.mjs`, duplicated `ui/static/js`, FontAwesome CDN? (self-host the small subset or use inline SVG icons), Bootstrap JS if only used for modals (the app already has a confirm modal).

Keep: TypeScript, Vite, Vitest.

### Image size

The current final stage already ships without LibreOffice, libpq, or curl (ODT export uses the pure-Python odfpy path; see `Dockerfile`). Remaining bulk is the full Python user install.

---

## 12. CI and tests

### Current

- 7+ jobs: lint, Python tests at **97% coverage**, frontend build, security grep, CLI tests + CLI ASGI tests, dependency audit, conditional E2E smoke.
- ~68k LOC Python tests; Playwright suite sized per [`e2e/README.md`](../e2e/README.md).
- Separate CLI integration suite.

### Target

| Job | What runs | Target time |
|---|---|---|
| `lint` | ruff | < 1 min |
| `test` | core unit + API tests, coverage **80% of core modules** | < 5 min |
| `web` | `tsc --noEmit`, Vitest, Vite build | < 3 min |
| `e2e-smoke` | ~20 Playwright tests: setup, add job, pipeline (fake LLM), export, status | < 10 min |
| `docker` | build image, start, hit `/health` | < 6 min |

Keep a weekly CodeQL/dependency scan if desired. Delete `clone-stats.yml`, `pages.yml`, the 97% global gate, and the CLI jobs (they move with the CLI).

Test strategy after the rewrite:

- Pipeline tests with a fake LLM adapter (no network, no sleeps).
- Schema/validation tests for each agent output.
- API contract tests for the ~18 endpoints.
- Score arithmetic tests with fixture requirements.
- 20 end-to-end tests, not the current full suite.
- No tests for deleted features.

---

## 13. Migration plan

### Option A — in-place diet (incremental)

1. **Phase 0 — decisions (0.5 day).** Confirm local-first, feature kill list, CLI/extension fate, schema reset vs data import.
2. **Phase 1 — runtime and packaging (2–3 days).** Local mode, auto-secrets, `/setup`, single-container image, `uvx`/`pipx` launcher, remove `.env` requirement. This alone fixes the "hard to run" complaint.
3. **Phase 2 — delete features (4–5 days).** Remove mock interview, outreach, career tools, autofill, OAuth/SMTP/PAT, PostHog, legacy routes. Delete their tests, columns, cache helpers, WS events, and UI. Collapse 10 tabs to 3.
4. **Phase 3 — schema and pipeline (4–5 days).** Merge sessions into applications, replace LangGraph, deterministic scoring, polling, SQLite cache, dedup index, data importer.
5. **Phase 4 — CI, docs, hygiene (3–4 days).** One frontend build, 5 CI jobs, new docs, remove generated artifacts, squash migrations.

Total: **~3 weeks** for one developer, with a usable app after Phase 1 and a dramatically smaller one after Phase 2.

### Option B — clean v2 branch (recommended for "super simplify")

Copy the valuable assets — the five core prompts/agents, resume parsing, DOCX export, and the visual language — into a new shell of ~6,000 LOC. Reimplement auth (local mode), profile, applications, pipeline, and three tabs. Keep the old branch frozen for data export.

- Faster to a clean result: ~1.5–2 weeks.
- No risk of half-deleted references, stale tests, or hidden coupling.
- Cost: reimplementing profile/settings UI, plus a one-time data importer.

Given the current ratio (51k app LOC for a 5-step pipeline), Option B is likely cheaper than carefully untangling Option A.

### Risks

| Risk | Mitigation |
|---|---|
| Data loss during schema merge | Never mutate the v1 file; import into a new DB; keep a backup download. |
| Local mode exposed publicly | Bind `127.0.0.1` by default; refuse `0.0.0.0` without `ROLEMULE_MODE=server` + password. |
| SQLite concurrency | One worker, WAL, `busy_timeout`, short transactions; document "one container per data dir". |
| Feature removal upsets existing users | Keep a `v1` branch and an export path; publish a migration note. |
| Extension breakage | Version the ingest endpoint; extension moves to its own release cadence. |
| Prompt regressions during rewrite | Golden-output fixtures per agent; compare structure, not exact text. |

---

## 14. What not to simplify

- **Encryption at rest** for stored AI keys.
- **CSRF/CSP/security headers** and file-upload limits. Fewer middlewares, same protections.
- **Backups.** A "Download backup" button that zips `data/` is worth more than any admin panel.
- **Validation and error messages.** Simplify the code, not the user-facing failure modes.
- **SQLite durability settings.** WAL + busy timeout + single writer.
- **A path for server-mode auth.** Local-first does not mean auth-less forever.

---

## 15. Decisions needed before implementation

1. **Audience:** personal single-user install (local mode default), or multi-user server first? *Recommendation: local first, server mode as a thin add-on.*
2. **Feature scope:** keep interview prep and one-call CV advice; remove mock interview, outreach, and the six tools? *Recommendation: yes.*
3. **CLI and extension:** move both to separate packages/repos, keeping only job capture in the extension? *Recommendation: yes.*
4. **Schema:** reset with an import command, or preserve existing rows via a data migration? *Recommendation: reset + import; the current user base is small.*
5. **Execution:** in-place diet or clean v2 branch? *Recommendation: v2 branch, reusing the five agents and UI patterns.*

---

## Appendix A — target file tree

```
rolemule/
  app.py
  config.py
  db.py
  models.py
  auth.py
  pipeline.py
  llm.py
  agents/
    job_analyzer.py
    fit_scorer.py
    company_research.py
    cv_advisor.py
    cover_letter.py
    interview_prep.py
  services/
    resume.py
    documents.py
    backup.py
  api/
    applications.py
    profile.py
    settings.py
    extension.py
  web/
    templates/
      base.html
      dashboard.html
      application.html
      setup.html
      profile.html
      settings.html
    static/
      dist/            # built by Vite, shipped in wheel
  tests/
    test_pipeline.py
    test_scoring.py
    test_api.py
    test_documents.py
  e2e/
    core.spec.ts       # ~20 tests
```

## Appendix B — dependency diff

**Remove:** `langgraph`, `langgraph-checkpoint`, `langgraph-prebuilt`, `langgraph-sdk`, `langchain-core`, `langchain-protocol`, `langsmith`, `asyncpg`, `redis`, `odfpy`, `esbuild`, `bootstrap` JS (if unused).

**Keep:** `fastapi`, `starlette`, `jinja2`, `uvicorn`, `pydantic`, `pydantic-settings`, `sqlalchemy`, `aiosqlite`, `pyjwt`, `passlib[bcrypt]`, `cryptography`, `httpx`, `google-genai`, `python-docx`, `PyMuPDF`, `python-multipart`, `bleach`, `beautifulsoup4`, `tenacity`.

**Target:** one `uv.lock`, ~40 packages, Python 3.13, Node only in the frontend build stage.
