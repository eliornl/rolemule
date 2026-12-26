<p align="center"><em>One mule for every role.</em></p>

<p align="center"><a href="https://eliornl.github.io/rolemule/">https://eliornl.github.io/rolemule/</a></p>

<p align="center">
  <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/Python-blue.svg" alt="Python"></a>
  <a href="https://www.typescriptlang.org/"><img src="https://img.shields.io/badge/TypeScript-3178C6.svg" alt="TypeScript"></a>
  <a href="https://fastapi.tiangolo.com/"><img src="https://img.shields.io/badge/FastAPI-green.svg" alt="FastAPI"></a>
  <a href="https://langchain-ai.github.io/langgraph/"><img src="https://img.shields.io/badge/LangGraph-orange.svg" alt="LangGraph"></a>
  <a href="https://opensource.org/licenses/MIT"><img src="https://img.shields.io/badge/License-MIT-yellow.svg" alt="License: MIT"></a>
  <a href="https://github.com/eliornl/rolemule/stargazers"><img src="https://img.shields.io/github/stars/eliornl/rolemule?style=flat&logo=github" alt="GitHub Stars"></a>
  <a href="https://github.com/eliornl/rolemule/blob/main/docs/clone-stats.json"><img src="https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fraw.githubusercontent.com%2Feliornl%2Frolemule%2Fmain%2Fdocs%2Fclone-stats.json&query=total_clones&label=clones&logo=github&color=blue" alt="GitHub Clones"></a>
</p>

150 applications. One offer. Each application took 5+ manual steps across separate tools and tabs, with generic output — over an hour per application.

RoleMule compresses that to under 30 seconds: paste a job description, upload a PDF / TXT / DOCX, or pull the posting from any job site with the Chrome extension, and five AI agents analyze the role, score your fit, research the company, write a targeted cover letter, and produce resume tips — each stage feeding the next.

Track every application on one dashboard, plus tools for everything around it: interview prep, timed mock sessions, hiring outreach drafts, salary negotiation, job comparison, follow-ups, thank-you notes, and references.

Runs on your machine. No subscriptions — pick Gemini, OpenAI, Anthropic, DeepSeek, Z.ai, Meta, Moonshot, Hugging Face, or local Ollama in **Settings → AI Setup** and bring your own key (Ollama needs none). Nothing leaves your machine except calls to your AI provider.

*Here's what a completed application looks like:*

![RoleMule demo](docs/demo.gif)

---

[AI Agents](#ai-agents) · [Career Tools](#six-career-tools) · [Quick Start](#quick-start) · [CLI](#cli) · [AI Provider / API Key](#ai-provider--api-key) · [Chrome Extension](#chrome-extension) · [Password recovery](#password-recovery-operator-run) · [Developer Setup](#developer-setup) · [Environment Variables](#environment-variables) · [How It Works](#how-it-works) · [Project Structure](#project-structure) · [Contributing](#contributing) · [License](#license)

---

## AI Agents

Paste a job description (or upload PDF / TXT / DOCX) and five agents run automatically:

| Agent | What it produces |
|-------|-----------------|
| **Job Analyzer** | Structured breakdown of requirements, skills, and ATS keywords |
| **Profile Matcher** | Fit score, strengths to highlight, gaps to address, application strategy |
| **Company Research** | Culture, leadership style, interview approach, watch-out notes |
| **Resume Advisor** | Per-bullet rewrites, ATS alignment score, before-you-submit checklist |
| **Cover Letter Writer** | Personalized cover letter, regenerate with one click |

Four more agents run **on demand** from the application detail page (after the workflow completes):

| Agent | What it produces |
|-------|-----------------|
| **Interview Prep** | Role-specific questions, model answers, STAR frameworks, and process tips (static guide on the Interview tab) |
| **CV Optimizer** | Iterative evaluate→revise loop: AI hiring manager scores your CV, AI applicant rewrites it, repeats until score threshold or max iterations. Outputs an optimized CV, cover letter, and **Download CV** (`.odt` — LibreOffice when `soffice` is present, else the built-in exporter — falling back to `.docx`; see [USER_GUIDE.md](USER_GUIDE.md#cv-optimization)). |
| **Mock Session** | Timed conversational mock session (HR / Pro / Manager; 10/15/20 min) with browser voice or typed answers and a scored debrief — see [USER_GUIDE.md](USER_GUIDE.md#mock-session) |
| **Hiring Outreach** | Public web contact suggestions and copy-ready outreach drafts on the Outreach tab (you send them yourself — no send integration) — see [USER_GUIDE.md](USER_GUIDE.md#hiring-outreach) |

## Six career tools

Standalone tools you can use any time — no job application needed:

| Tool | What it does |
|------|-------------|
| **Follow-up Email** | Post-application and post-interview follow-ups |
| **Thank You Note** | Interviewer thank you note, ready to send |
| **Salary Coach** | Negotiation script based on your offer and market data |
| **Rejection Analyzer** | Lessons learned and re-application strategy from a rejection email |
| **Reference Request** | Professional reference request for a specific contact |
| **Job Comparison** | Side-by-side comparison of 2–3 open roles |

## Quick Start

**Python** (needs [Python 3.11+](https://www.python.org/downloads/)):

```bash
uvx rolemule serve        # or: pipx install rolemule && rolemule serve
```

**Docker** (needs [Docker Desktop](https://www.docker.com/products/docker-desktop/)):

```bash
docker run -d --name rolemule -p 127.0.0.1:8000:8000 \
  -v rolemule-data:/app/data ghcr.io/eliornl/rolemule:latest
```

**From a clone** (Python 3.11+ and Node.js):

```bash
git clone https://github.com/eliornl/rolemule.git
cd rolemule
make setup && make start-local    # Windows: just setup && just start-local
```

Open **http://localhost:8000** (secrets and database are created automatically on first start), create an account, finish profile setup, and add an AI key in **Settings → AI Setup** (see [AI Provider](#ai-provider--api-key)). The Chrome extension comes from this repo — see [Chrome Extension](#chrome-extension).

To stop: `make docker-down` (Docker, keeps data) · `make docker-reset` (wipes Docker data) · `make db-reset` (deletes local SQLite files). Back up anytime with `make backup` (restore via `scripts/restore_backup.py`). Updates and LAN access: [docs/SELF_HOSTING.md](docs/SELF_HOSTING.md).

---

## CLI

Terminal client for the same API — scripting, automation, and AI assistants (Cursor, Claude Code, Codex). Installed with the pip package or `make setup` (`venv/bin/rolemule`).

```bash
rolemule doctor                          # check connectivity (server must be running)
rolemule auth login                      # or: rolemule auth token set (paste a browser JWT)
rolemule --format json workflow analyze job.txt --wait
rolemule apps list
rolemule profile export --out export.json        # export all account data
rolemule workflow resume SESSION_ID               # resume a failed workflow from its last checkpoint
rolemule workflow watch SESSION_ID                  # live WebSocket progress
rolemule workflow results SESSION_ID --section cover-letter --out letter.md
```

Global flags go before the subcommand. Use `--no-pager` when piping; destructive commands require `--confirm`. Completion: `rolemule --install-completion`. Personal access tokens (for scripts) cannot mint tokens, refresh into a session, change BYOK keys, export, or clear account data.

Full reference: **[docs/cli-reference.md](docs/cli-reference.md)** · Tests: `make cli-test`

---


## AI Provider / API Key

Each user picks a provider in **Settings → AI Setup** (`gemini`, `openai`, `anthropic`, `deepseek`, `glm`, `meta`, `kimi`, `huggingface`, `custom`, or `ollama`) and adds a BYOK API key for providers that require one; Ollama needs no key. Model choice is optional (system default, or pick from the provider's list).

**`LLM_PROVIDER` / server API keys** are for health checks and server fallback only — never a substitute for a user's BYOK key on generate paths. Server-side defaults: [`.env.local.example`](.env.local.example).

### Custom OpenAI-compatible provider

Custom AI supports OpenAI-compatible API gateways and self-hosted AI services.

The server operator must configure the gateway base URL and model in the environment:

```env
CUSTOM_API_BASE_URL=http://localhost:8317/v1
CUSTOM_MODEL=your-model-id
```

- `CUSTOM_API_BASE_URL`: The gateway's OpenAI-compatible API base URL, including `/v1` where required.
- `CUSTOM_MODEL`: A model identifier supported by the configured gateway.
- `CUSTOM_API_KEY`: Optional server-side API key for health checks and fallback.

After restarting RoleMule, users can select **Custom AI (OpenAI-compatible)** in **Settings → AI Setup**, enter their gateway API key, and save it.

The gateway URL and model are managed by the server operator, while API keys are stored separately for each user. Custom AI uses the configured model for all workflow steps, including efficiency mode.

Only configure trusted gateways. Use HTTPS when connecting to remote services, and never commit API keys to source control.


---

## Chrome Extension

**Analyze This Job** and **Match Form To Profile** in one click, one Chrome extension—any job site.

1. Open **chrome://extensions** in Chrome
2. Enable **Developer Mode** (toggle, top-right corner)
3. Click **Load unpacked**
4. Select the `extension/` folder from this repo

The extension appears in your Chrome toolbar. Browse jobs naturally. When you find one you like, use **Analyze This Job** to send the posting to your dashboard for the full AI workflow, or use **Match Form To Profile** to fill application forms from your profile (AI mapping plus deterministic rules for screening and contact fields — always review before submit).

Details — self-hosted server URL override, supported sites, troubleshooting: [extension/README.md](extension/README.md).

---

## Password recovery (operator-run)

No email-based reset and no Google sign-in in this build. The instance operator resets a forgotten password on the host — `python scripts/reset_password.py you@example.com` (`docker exec -it rolemule …` in Docker). See [docs/SELF_HOSTING.md](docs/SELF_HOSTING.md).

---

## Developer Setup

**No Docker** — `make setup && make start-local` once, then:

```bash
make dev            # restart the FastAPI server (SQLite in ./data)
```

**Frontend changes** — after editing any TypeScript or CSS under `ui/`, rebuild assets and hard-refresh:

```bash
make build-frontend    # rebuilds dist/ and updates manifest.json
# Then Cmd+Shift+R in the browser (no server restart needed in dev mode)
```

**Windows** — use `just setup && just start-local` instead of `make`. For Docker from a clone, `just start` works in a stock PowerShell session (no Git Bash needed); the `test`/`db-reset` recipes still need Git Bash or WSL2.

### Common make commands

| Command | What it does |
|---------|-------------|
| `make setup && make start-local` | No Docker: venv/deps, then schema + start app |
| `make dev` / `just dev` | FastAPI dev server with auto-reload (SQLite in `./data`) |
| `make setup` / `just setup` | Venv + Python/Node deps + CLI + frontend build |
| `make build-frontend` | Compile and content-hash JS/CSS assets |
| `make migrate` | Create/upgrade the SQLite schema |
| `make test` | Canonical test suite (CI coverage gate; live-server tests excluded) |
| `make cli-test` · `make lint` | CLI tests · ruff |
| `make start` / `make start-image` | Docker: build this checkout / pull published image (background) |
| `make docker-down` · `make docker-reset` | Stop Docker (keep data / wipe volumes) |
| `make docker-logs` | Tail the Docker app log |

Full list (`stop-local`, `package`, `backup`, `db-reset`, `clean`, …): [CONTRIBUTING.md](CONTRIBUTING.md).

---

## Environment Variables

No `.env` file is required: secrets are auto-generated into `<data>/secrets.json` (mode `0600`) on first start. Copy `.env.local.example` to `.env` only to override a default. There is no Redis/PostgreSQL configuration — SQLite and the in-process cache are the only backend.

| Variable | Default | Purpose |
|----------|---------|---------|
| `ROLEMULE_DATA_DIR` | `./data` (`/app/data` in Docker) | DB, secrets, resumes, backups |
| `JWT_SECRET`, `ENCRYPTION_KEY` | Auto-generated | Token signing; BYOK key encryption — back up `secrets.json` with the DB |
| `LLM_PROVIDER`, `*_API_KEY`, `*_MODEL` | `gemini`, empty | Server health/admin fallback only; users pick provider/model via **Settings → AI Setup** |
| `LLM_EFFICIENCY_MODE` | `cheap` | Secondary steps use your provider's lite model on your key, escalating to your selected model only if needed; any other value disables this |
| `BASE_URL` | `http://localhost:8000` | Public origin for links (e.g. security.txt) |
| `DEBUG` | `false` | `true` only for local development |
| `ALLOWED_HOSTS` | — | Add your LAN IP for LAN access |
| `ADMIN_EMAILS` | — (deny all) | Operator allowlist for admin endpoints (maintenance toggle, metrics, cache/LLM stats): session accounts only, PATs never qualify; `*` restores legacy any-signed-in |

**Optional decision model** (`DECISION_MODEL_*`, off by default): a self-hosted Jev-compatible decision endpoint (e.g. Kev) the server may consult alongside the LLM. `DECISION_MODEL_MODE=off|shadow|active` — off never calls it, shadow only logs agreement with the LLM, active uses its answers at/above `DECISION_MODEL_MIN_CONFIDENCE`. Server-side only (users never configure it); any failure or low confidence falls back to the LLM path. Details and defaults: [`.env.local.example`](.env.local.example).

Full reference with comments: [`.env.local.example`](.env.local.example)

---

## How it works

```
Browser / Chrome Extension
         │
         ▼
┌──────────────────────────────┐
│         FastAPI app          │  Python 3.11+ (3.13 in Docker/CI), async
│    uvicorn · port 8000       │
└──────────┬───────────────────┘
           │
           ├── SQLite file   users, profiles, job applications, workflow sessions, agent outputs
           ├── In-process    caching, rate limiting, auth fast-path, background task locks
           │
           └── Five-Agent Pipeline (`get_llm_client()` + LangGraph)
                  Job Analyzer
                       ↓
                 Profile Matcher  ← gates on low fit score
                       ↓
               Company Research
                       ↓
        Resume Advisor + Cover Letter Writer  (parallel)

         Interview Prep · CV Optimizer · Mock Session · Hiring Outreach  ← on demand
         Six career tools  ← standalone (no job application required)
```

Frontend: server-rendered HTML + **TypeScript** (Vite-bundled per page), no React/Vue. CSS is esbuild-minified; JS is built from `ui/src/` into content-hashed bundles. The Chrome extension uses Manifest V3 and posts directly to your local server.

---

## Project Structure

```
rolemule/                   # GitHub: eliornl/rolemule (local folder may still be applypilot/)
├── main.py                 # FastAPI app entry point
├── cli/                    # RoleMule CLI (Typer; command: rolemule)
├── rolemule_client/        # Sync HTTP client for the CLI
├── agents/                 # Workflow agents + interview prep + mock interview +
│                           # hiring outreach + CV optimizer loop + 6 career tools
├── workflows/              # LangGraph pipeline orchestration and state schema
├── api/                    # FastAPI route handlers (/api/v1/...)
├── config/                 # Settings (Pydantic BaseSettings + .env)
├── models/                 # SQLAlchemy ORM models, DB setup, schema versioning (schema_version.py)
├── utils/                  # Auth, cache, encryption, multi-provider LLM (`utils/llm/`)
├── extension/              # Chrome Extension (Manifest V3)
├── ui/                     # HTML templates + TypeScript frontend + CSS
│   ├── src/                # TypeScript page entries + shared modules (Vite)
│   ├── index.html          # Landing page
│   ├── dashboard/          # Dashboard pages (incl. application detail, 10 tabs)
│   ├── auth/               # Login, register, password change, tokens
│   ├── profile/            # Profile setup
│   ├── partials/           # Shared template fragments (navbars)
│   └── static/             # CSS/img source + dist/ build output (gitignored)
├── tests/                  # Unit + integration tests (pytest)
│   ├── test_agents/        # Agent unit tests
│   ├── test_api/           # API integration tests (no live server needed)
│   ├── test_cli/           # CLI tests (CliRunner, mocked HTTP)
│   └── test_cli_integration/  # CLI against ASGITransport
├── e2e/                    # Playwright end-to-end tests
├── docs/                   # Demo GIF, logo, CLI reference, self-hosting guide
├── scripts/                # Backup/restore, password reset, DB init, CI helpers
├── site/                   # GitHub Pages mirror of the landing site
├── docker-compose.yml      # Single app container + ./data volume (SQLite)
├── Dockerfile              # Multi-stage build: Node (frontend) → Python 3.13
├── Makefile                # Dev workflow shortcuts (macOS / Linux)
├── Justfile                # Same shortcuts for Windows (just)
├── pyproject.toml          # Package metadata + `rolemule` console script
├── requirements.txt        # Pinned Python dependencies (from requirements.in)
├── CHANGELOG.md            # Version history
├── CONTRIBUTING.md         # Contribution guide
├── CODE_OF_CONDUCT.md      # Contributor Covenant
├── SECURITY.md             # Private vulnerability reporting
├── .github/                # Issue & PR templates, CI
├── USER_GUIDE.md           # End-user documentation
└── .env.local.example      # Optional config overrides (copy to .env only if needed)
```

---

## Contributing

Contributions are welcome. Open an issue first to discuss what you'd like to change.

1. Fork the repo
2. Create a feature branch: `git checkout -b feature/my-feature`
3. Make your changes and run the tests: `make test`
4. Open a pull request

See [CONTRIBUTING.md](CONTRIBUTING.md) for setup, code style, and the PR checklist. Security issues: [SECURITY.md](SECURITY.md). Community standards: [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).

---

## License

[MIT](LICENSE) — use it, fork it, modify it, self-host it.
