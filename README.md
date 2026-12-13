<p align="center">
  <img src="docs/logo.svg" width="280" height="64" alt="RoleMule">
</p>

<p align="center"><em>One mule for every role.</em></p>

<p align="center"><a href="https://eliornl.github.io/rolemule/">https://eliornl.github.io/rolemule/</a></p>

<p align="center"><sub>AI assistants: summary at <a href="https://eliornl.github.io/rolemule/llms.txt">eliornl.github.io/rolemule/llms.txt</a></sub></p>

[![Python](https://img.shields.io/badge/Python-blue.svg)](https://www.python.org/downloads/)
[![FastAPI](https://img.shields.io/badge/FastAPI-green.svg)](https://fastapi.tiangolo.com/)
[![LangGraph](https://img.shields.io/badge/LangGraph-orange.svg)](https://langchain-ai.github.io/langgraph/)
[![SQLite](https://img.shields.io/badge/SQLite-003B57.svg)](https://www.sqlite.org/)
[![TypeScript](https://img.shields.io/badge/TypeScript-3178C6.svg)](https://www.typescriptlang.org/)
[![Chrome Extension](https://img.shields.io/badge/Chrome-Extension-4285F4.svg)](https://developer.chrome.com/docs/extensions/)
[![Gemini](https://img.shields.io/badge/Gemini-4285F4.svg)](https://ai.google.dev/gemini-api)
[![OpenAI](https://img.shields.io/badge/OpenAI-412991.svg)](https://platform.openai.com/)
[![Anthropic](https://img.shields.io/badge/Anthropic-D4A27F.svg)](https://www.anthropic.com/)
[![Ollama](https://img.shields.io/badge/Ollama-000000.svg)](https://ollama.com/)
[![Claude](https://img.shields.io/badge/Claude-D97757.svg)](https://claude.ai/code)
[![Cursor](https://img.shields.io/badge/Cursor-000000.svg)](https://cursor.com)

<p align="center">
  <a href="https://opensource.org/licenses/MIT"><img src="https://img.shields.io/badge/License-MIT-yellow.svg" alt="License: MIT"></a>
</p>

<p align="center">
  <a href="https://github.com/eliornl/rolemule/stargazers"><img src="https://img.shields.io/github/stars/eliornl/rolemule?style=flat&logo=github" alt="GitHub Stars"></a>
  <a href="https://github.com/eliornl/rolemule/blob/main/docs/clone-stats.json"><img src="https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fraw.githubusercontent.com%2Feliornl%2Frolemule%2Fmain%2Fdocs%2Fclone-stats.json&query=total_clones&label=clones&logo=github&color=blue" alt="GitHub Clones"></a>
</p>

150 applications. One offer. Each application took 5+ manual steps.

Separate tools, separate tabs, separate sites — none of them talking to each other. Generic output. Over an hour per application.

Paste a job description, upload a PDF / TXT / DOCX, or pull the posting from any job site with the Chrome extension — and five AI agents run an orchestrated pipeline in under 30 seconds: analyzing the role, scoring your fit, researching the company, writing a targeted cover letter, and producing resume tips for the role. Sequential where it needs to be, parallel where it can be, each agent's output feeding the next.

Also includes a dashboard to track every application. And tools for everything around it: interview prep, timed mock sessions, hiring outreach drafts, salary negotiation, job comparison, follow-ups, thank you notes, and references.

Runs on your machine. No subscriptions — each user picks Gemini, OpenAI, Anthropic, DeepSeek, GLM, Meta, Kimi, Hugging Face, or local Ollama in **Settings → AI Setup** and brings their own key (Ollama needs none).

*Here's what a completed application looks like:*

![RoleMule demo](docs/demo.gif)

---

[AI Agents](#ai-agents) · [Career Tools](#six-career-tools) · [Quick Start](#quick-start) · [CLI](#cli) · [AI Provider / API Key](#ai-provider--api-key) · [Chrome Extension](#chrome-extension) · [Highlights](#highlights) · [Optional Features](#optional-features) · [Developer Setup](#developer-setup) · [Environment Variables](#environment-variables) · [How It Works](#how-it-works) · [Project Structure](#project-structure) · [Contributing](#contributing) · [License](#license)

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

One process. Data is a SQLite file in `./data`. No PostgreSQL, Redis, or PostHog.

**Docker** (any OS — needs [Docker Desktop](https://www.docker.com/products/docker-desktop/)). No clone, no `.env`:

```bash
docker run -d --name rolemule -p 127.0.0.1:8000:8000 \
  -v rolemule-data:/app/data ghcr.io/eliornl/rolemule:latest
# …or, from a checkout: docker compose up -d
```

See [docs/SELF_HOSTING.md](docs/SELF_HOSTING.md) for updates, backups, and LAN/server access.

**Python** (no Docker, no Node — needs [Python 3.11+](https://www.python.org/downloads/)):

```bash
uvx rolemule serve        # or: pipx install rolemule && rolemule serve
```

Same zero-config start (data in `./data`, **http://localhost:8000**). The Chrome extension still comes from the repo — clone it or download the `extension/` folder (see [Chrome Extension](#chrome-extension)).

**From a clone** (Python 3 + Node.js):

```bash
git clone https://github.com/eliornl/rolemule.git
cd rolemule
make start-local    # Windows: just setup && just migrate && just dev
```

First start auto-generates secrets into the data directory (`secrets.json`, mode `0600`), creates the SQLite database, and serves **http://localhost:8000** — no `.env` file needed.

Then create an account, finish profile setup, and add an AI key in **Settings → AI Setup**.

```bash
make docker-down    # stop Docker
make docker-reset   # stop Docker and wipe ./data volume
make db-reset       # delete local SQLite files
```

---

## CLI

Terminal client for the same API — useful for scripting, AI assistants (Cursor, Claude Code, Codex), and automation.

**Server too:** with the pip package, `rolemule serve` starts the bundled web server — see [Quick Start](#quick-start).

**Installed automatically** by `make setup`, `make start-local`, and `just setup`. The command lives in the venv:

```bash
source venv/bin/activate    # macOS/Linux
rolemule doctor
```

Or without activating: `venv/bin/rolemule doctor` (Windows: `venv\Scripts\rolemule.exe`).

**Docker only (`make start`):** the app runs in containers; run **`make setup` once on the host** if you also want the CLI on your machine (same venv + `rolemule` command).

**First session** (server must be running):

```bash
rolemule auth login              # or: rolemule auth token set  (OAuth users)
rolemule profile status          # complete profile if needed
rolemule workflow analyze job.txt --wait --format json
rolemule apps list
rolemule apps show APP_ID        # summary + workflow session link
```

**Automation / scripts:** create a personal access token (shown once) and save it locally:

```bash
rolemule auth token create --name "CI" --save
rolemule workflow results SESSION_ID --section cover-letter --out letter.md
rolemule workflow watch SESSION_ID   # live WebSocket progress
rolemule config set --base-url https://your-server.example.com
```

Use `--no-pager` when piping long human output. Destructive commands require `--confirm` (e.g. `profile resume delete --confirm`).

**Shell completion:** run `rolemule --install-completion` from your terminal (auto-detects bash/zsh/fish).

Full command reference: **[docs/cli-reference.md](docs/cli-reference.md)** (shell aliases included) · Tests: `make cli-test`

---

## AI Provider / API Key

Each user **must** pick an AI provider in **Settings → AI Setup** (`gemini`, `openai`, `anthropic`, `deepseek`, `glm`, `meta`, `kimi`, `huggingface`, or `ollama`) and add a BYOK API key for cloud providers. Ollama needs no key. Model is optional (system default or pick from the provider list).

1. Open **Settings → AI Setup**
2. Select a provider
3. Paste your API key (Gemini / OpenAI / Anthropic / DeepSeek / GLM / Meta / Kimi / Hugging Face) — or choose Ollama for local inference
4. Optionally pick a preferred model

**Vertex AI (self-hosted admins):** set `USE_VERTEX_AI=true` so users do not need a personal key (Gemini path).

**`LLM_PROVIDER` / server API keys** are for health checks and admin fallback only — they are **not** used as a substitute for user BYOK on generate paths (except Vertex).

See [`.env.local.example`](.env.local.example) and `.claude/rules/llm-integration.mdc`.

---

## Chrome Extension

**Analyze This Job** and **Match Form To Profile** in one click, one Chrome extension—any job site.

1. Open **chrome://extensions** in Chrome
2. Enable **Developer Mode** (toggle, top-right corner)
3. Click **Load unpacked**
4. Select the `extension/` folder from this repo

The extension appears in your Chrome toolbar. Browse jobs naturally. When you find one you like, use **Analyze This Job** to send the posting to your dashboard for the full AI workflow, or use **Match Form To Profile** to fill application forms from your profile (AI mapping plus deterministic rules for screening and contact fields — always review before submit).

---

## Highlights

- **Local-first** — one process and a SQLite file in `./data`. AI uses your BYOK key (or local Ollama). Google OAuth / SMTP / PostHog are optional.
- **Full profile system** — work experience, education, skills, career preferences (plus work authorization / resume for extension autofill); agents use your profile in every output.
- **BYOK AI keys** — each user picks a provider and adds their own key via Settings (or uses Ollama / Vertex admin mode).
- **Google OAuth** — optional "Continue with Google" alongside standard email/password.
- **Multi-user ready** — JWT auth, personal access tokens for the CLI, encrypted key storage, rate limiting per user, soft delete.
- **No analytics by default** — PostHog is disabled unless you explicitly enable it in `.env`.
- **Data ownership** — everything lives in `./data/rolemule.db`. Delete that file and it's gone.

---

## Optional Features

### Password reset emails (SMTP)

For a personal single-user setup this is usually not needed. To enable:

```bash
# Add to .env:
SMTP_HOST=smtp.gmail.com
SMTP_PORT=587
SMTP_USERNAME=your-gmail@gmail.com
SMTP_PASSWORD=your-app-password        # myaccount.google.com/apppasswords
SMTP_FROM_EMAIL=your-gmail@gmail.com
SMTP_FROM_NAME=RoleMule
DISABLE_EMAIL_VERIFICATION=false       # require email verification on sign-up
```

### Continue with Google (OAuth)

1. [Google Cloud Console](https://console.cloud.google.com/) → APIs & Services → Credentials
2. Create an OAuth 2.0 Client ID (Web application)
3. Set authorized redirect URI: `http://localhost:8000/api/v1/auth/google/callback`
4. Add to `.env`:

```bash
GOOGLE_CLIENT_ID=your-client-id.apps.googleusercontent.com
GOOGLE_CLIENT_SECRET=your-client-secret
```

### Analytics (PostHog)

Disabled by default. To enable:

1. Create a free project at [posthog.com](https://posthog.com)
2. Add to `.env`:

```bash
POSTHOG_ENABLED=true
POSTHOG_API_KEY=phc_your-api-key
POSTHOG_HOST=https://us.i.posthog.com   # or your self-hosted instance
```

### Vertex AI (server admins)

Use this if you have a Google Cloud project and want to use Vertex AI instead of per-user BYOK. End users skip personal keys when Vertex is enabled — otherwise they pick a provider and add their own key in **Settings → AI Setup**.

```bash
USE_VERTEX_AI=true
VERTEX_AI_PROJECT=your-gcp-project-id
VERTEX_AI_LOCATION=global   # required for gemini-3-* models (code default is global)
```

Requires [Application Default Credentials](https://cloud.google.com/docs/authentication/application-default-credentials) (`gcloud auth application-default login`) or a service account in the environment.

---

## Developer Setup

**No Docker** — `make start-local` once, then:

```bash
make dev            # restart the FastAPI server (SQLite in ./data)
```

**Frontend changes** — after editing any TypeScript or CSS under `ui/`, rebuild assets and hard-refresh:

```bash
make build-frontend    # rebuilds dist/ and updates manifest.json
# Then Cmd+Shift+R in the browser (no server restart needed in dev mode)
```

**Linux / Windows without Docker** — `make setup` then `make migrate` then `make dev` (or `just` on Windows).

### All make commands

| Command | What it does |
|---------|-------------|
| `make start-local` | No Docker: setup + SQLite schema + start app |
| `make stop-local` | Reminder only — stop the app with Ctrl+C |
| `make start` / `just start` | Docker: build this checkout + start the app (background) |
| `make start-image` / `just start-image` | Docker: pull the published image + start the app (background) |
| `make docker-down` / `just docker-down` | Stop Docker services, keep data |
| `make docker-reset` / `just docker-reset` | Stop Docker services, wipe data volumes |
| `make docker-logs` / `just docker-logs` | Tail the Docker app log |
| `make setup` / `just setup` | Dev setup: venv + Python/Node deps + **CLI** + frontend build |
| `make dev` / `just dev` | Start FastAPI dev server with auto-reload (SQLite in `./data`) |
| `make migrate` / `just migrate` | Create/upgrade the SQLite schema (`scripts/init_db.py`) |
| `make build-frontend` / `just build-frontend` | Compile and content-hash JS/CSS assets |
| `make test` / `just test` | Run the test suite |
| `make cli-test` / `just cli-test` | Run CLI tests (`tests/test_cli/`) |
| `make lint` / `just lint` | Run ruff linter |
| `make clean` | Remove venv and compiled artefacts |

---

## Environment Variables

No `.env` file is required: secrets are auto-generated into `<data>/secrets.json` on first start. Copy `.env.local.example` to `.env` only to override a default. There is no Redis/PostgreSQL configuration — SQLite and the in-process cache are the only backend.

| Variable | Default | Description |
|----------|---------|-------------|
| `JWT_SECRET` | Auto-generated | Signs auth tokens |
| `ENCRYPTION_KEY` | Auto-generated | Encrypts stored API keys |
| `ROLEMULE_DATA_DIR` | `./data` (`/app/data` in Docker) | Where the SQLite DB, secrets, resumes, and backups live |
| `ROLEMULE_MODE` | `local` | `local` (loopback HTTP) or `server` (behind an HTTPS proxy) |
| `LLM_PROVIDER` | `gemini` | Health/admin fallback provider only (`gemini` \| `openai` \| `anthropic` \| `ollama` \| `deepseek` \| `glm` \| `meta` \| `kimi` \| `huggingface`) — users pick via **Settings → AI Setup** |
| `GEMINI_API_KEY` | _(empty)_ | Server Gemini key for health/admin; users add BYOK in Settings |
| `GEMINI_MODEL` | `gemini-3.8-flash` | Default Gemini model (overridable per user when BYOK) |
| `OPENAI_API_KEY` | _(empty)_ | Server OpenAI key for health/admin; users add BYOK in Settings |
| `OPENAI_MODEL` | `gpt-6-luna` | Default OpenAI model |
| `ANTHROPIC_API_KEY` | _(empty)_ | Server Anthropic key for health/admin; users add BYOK in Settings |
| `ANTHROPIC_MODEL` | `claude-sonnet-5-5` | Default Anthropic model |
| `OLLAMA_BASE_URL` | `http://127.0.0.1:11434` | Ollama host when user selects Ollama |
| `OLLAMA_MODEL` | `gemma4` | Default Ollama model |
| `DEEPSEEK_MODEL` | `deepseek-flash` | Default DeepSeek model |
| `GLM_MODEL` | `glm-5.3-flash` | Default GLM (Z.ai) model |
| `META_MODEL` | `muse-spark-1.3` | Default Meta (Muse Spark) model |
| `KIMI_MODEL` | `kimi-k3.1-pro` | Default Kimi (Moonshot) model; key via `KIMI_API_KEY` or `MOONSHOT_API_KEY` |
| `HUGGINGFACE_MODEL` | `deepseek-ai/DeepSeek-V4.1-Flash` | Default Hugging Face Inference Providers model; key via `HUGGINGFACE_API_KEY` or `HF_TOKEN` |
| `BASE_URL` | `http://localhost:8000` | Used in password-reset and verification email links |
| `DISABLE_EMAIL_VERIFICATION` | `true` | Set `false` when SMTP is configured |
| `GOOGLE_CLIENT_ID` | _(empty)_ | Enables "Continue with Google" |
| `SMTP_HOST` | _(empty)_ | Enables password-reset emails |
| `DEBUG` | `false` | Set `true` only for local development |
| `USE_VERTEX_AI` | `false` | Server-admin: use Google Cloud Vertex AI instead of a direct API key |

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
           ├── In-process    caching, rate limiting, auth state, background task locks
           │
           └── Five-Agent Pipeline (`get_llm_client()` + LangGraph)
                  Job Analyzer
                       ↓
                 Profile Matcher  ← gates on low fit score
                       ↓
               Company Research
                       ↓
        Resume Advisor + Cover Letter Writer  (parallel)

        Interview Prep     ← on demand (static guide on Interview tab)
        CV Optimizer       ← on demand after workflow (hiring manager ↔ reviser loop)
        Mock Session       ← on demand timed conversational mock (HR/Pro/Manager)
        Hiring Outreach    ← on demand public-web contacts + copy-only drafts
        Six career tools   ← standalone (no job application required)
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
├── models/                 # SQLAlchemy ORM models and database setup
├── utils/                  # Auth, email, cache, encryption, multi-provider LLM (`utils/llm/`)
├── models/schema_version.py     # SQLite schema versioning (PRAGMA user_version)
├── extension/              # Chrome Extension (Manifest V3)
├── ui/                     # HTML templates + TypeScript frontend + CSS
│   ├── src/                # TypeScript page entries + shared modules (Vite)
│   ├── index.html          # Landing page
│   ├── dashboard/          # Dashboard pages (incl. application detail, 10 tabs)
│   ├── auth/               # Login, register, verify, reset password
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
└── .env.local.example      # Config template (make start copies this to .env)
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
