# Contributing to RoleMule

Thank you for contributing. RoleMule is a single maintainer's open-source
project; bug reports, docs, and code are all welcome. This project follows
the [Contributor Covenant](CODE_OF_CONDUCT.md).

## Reporting bugs / suggesting features

Open a GitHub issue first (small fixes can go straight to a PR). For bugs
include: expected vs. actual behavior, minimal reproduction steps, the full
error, and your environment (OS, Docker vs. local, Python version, browser
for UI issues). For Docker issues attach `make docker-logs` output.

Security vulnerabilities: **do not open a public issue** — see
[SECURITY.md](SECURITY.md).

## Development setup

Prerequisites: Docker, **or** Python 3.11+ with Node.js 22+ (macOS also
uses Homebrew for the no-Docker path). SQLite and the in-process cache are
built in — no PostgreSQL/Redis to install. Windows: use `just`
(`winget install Casey.Just`) where `make` commands appear.

```bash
git clone https://github.com/eliornl/rolemule.git && cd rolemule

make start          # Docker: build this checkout and run (background)
make start-image    # Docker: pull the published image instead
make docker-logs    # tail logs · make docker-down · make docker-reset (wipes data)

make start-local    # no Docker (macOS): schema + serve (after `make setup`)
make setup          # manual: venv + Python/Node deps + CLI + frontend build
make migrate && make dev   # then serve at http://localhost:8000
```

No `.env` editing is needed: secrets auto-generate into `data/secrets.json`
on first start. Copy `.env.local.example` to `.env` only to override a
default. Python deps: edit `requirements.in` (mirror direct deps in
`pyproject.toml`), regenerate with
`pip install -r requirements.in && pip freeze > requirements.txt`, run
`pip check`. Never hand-edit pinned versions in `requirements.txt`.

Additional make/just targets: `stop-local`, `migrate-status`, `package`
(wheel + sdist), `backup`, `db-reset`, `clean`, `clean-frontend`,
`check-rules` (validates `.claude/rules/`), `release-check`.

## Tests and checks

```bash
make test           # canonical in-process pytest suite (97% coverage gate)
make cli-test       # CLI tests (tests/test_cli/)
make lint           # ruff check .
make build-frontend # rebuild hashed assets after editing ui/; hard-refresh browser
```

Root-level `tests/test_*.py` files not in `scripts/ci_python_tests.sh` are
live-server tests (need a running instance) — don't run them as CI does.
The canonical suite list lives in that script; add new root in-process
files there.

E2E (Playwright, from `e2e/`):

```bash
npm install && npx playwright install chromium   # first time only
npm run test:smoke:ci   # PR gate (mocked smoke suite)
npm run test:chromium   # full Chromium suite (webServer auto-starts the app)
npm run test:headed     # visible browser
```

See [e2e/README.md](e2e/README.md) for modes and the spec map.

Frontend checks for UI changes:

```bash
cd ui && npm run typecheck   # strict TS (tsconfig.ci.json)
cd ui && npm run test        # Vitest shared-helper tests
make build-frontend
```

## Code style

The binding rules live in [`.claude/rules/`](.claude/rules/) (indexed by
[CLAUDE.md](CLAUDE.md)) — notably `rolemule-core.mdc` (any task),
`python-conventions.mdc`, `logging-patterns.mdc`, and
`frontend-js-strict.mdc`. The non-negotiables:

- **Never bare `HTTPException`** — use `APIError`/factories from
  `utils/error_responses.py`. Error namespaces: `AUTH_1xxx` · `VAL_2xxx` ·
  `RES_3xxx` · `RATE_4xxx` · `EXT_5xxx` · `CFG_6xxx` · `INT_9xxx`.
- **Nested JSON mutations need `flag_modified()`**; top-level assignment
  auto-tracks.
- **Background tasks use `get_session()`**, not request-scoped
  `get_database()`; top-level `except` logs use `exc_info=True`.
- **Logging:** `%s` + `sanitize_log_value()`/`mask_email()`, never f-strings
  with dynamic data; never wrap `%d`/`%f` args.
- **Pydantic v2:** `@field_validator` with module-level functions.
- Python: PEP 8, type hints on new/changed functions, `async/await` for
  I/O, imports grouped stdlib → third-party → local.
- TypeScript: import shared helpers from `ui/src/shared/` (don't duplicate);
  `escapeHtml()` for `.innerHTML`, `decodeEntities()` for `.textContent`;
  `showConfirm()` instead of native `confirm()`; no inline `style=`
  (CSP-blocked); templates use `asset_url()`, never hardcoded
  `/static/js|css`. Adding a page: entry in `ui/src/pages/`, register in
  `ui/vite.entries.json`, load via `asset_url()`, add to
  `ui/tsconfig.ci.json` if strict, then `make build-frontend`.

Never commit `AIzaSy…` dummy keys — import `DUMMY_GEMINI_API_KEY` from
`tests/gemini_test_keys.py`.

## Adding features

Checklists per feature type: `.claude/rules/adding-new-features.mdc`.
In short:

- **New endpoint:** Pydantic models + handler in the relevant `api/` file
  (existing routers auto-register; a new router needs
  `app.include_router(..., prefix="/api/v1/...")` in `main.py`). Tests in
  `tests/test_api/`.
- **New workflow agent:** `agents/` + wire into
  `workflows/job_application_workflow.py`. The pipeline is exactly 5 agents
  (Profile Matcher + Company Research in parallel, then gate, last two in
  parallel) — read the gate logic before touching the graph.
- **New career tool:** agent in `agents/` (see `agents/salary_coach.py`),
  models + endpoint in `api/tools.py`, tab/form in `ui/dashboard/tools.html`,
  tests in `tests/test_agents/` + `tests/test_api/`.
- **New DB column:** field in `models/database.py`, bump `CURRENT_VERSION`
  in `models/schema_version.py` with the migration SQL, `make migrate` to
  verify. Never edit an already-applied migration.

## Pull requests

1. Open an issue first for anything beyond a small fix.
2. Branch: `feature/my-feature` or `fix/my-fix`.
3. Run the checks above (`make test`, `make lint`, frontend/E2E if touched).
4. Open the PR against `main` and complete the PR template.

Commit messages: imperative, subject < 72 chars, conventional prefix
(`feat:`, `fix:`, `refactor:`, `docs:`, `chore:`, `test:`), body explains
*why*. Reference issues with `Closes #42`.

## Maintainers

CI (`.github/workflows/`): `ci.yml` (ruff + rules-drift check, Python
suites with the 97% coverage gate, CLI tests, frontend build, security
grep, conditional E2E smoke), `codeql.yml`, `audit.yml`, `e2e-nightly.yml`,
`e2e-weekly-browsers.yml`, `release.yml`, `pages.yml`, `clone-stats.yml`.
The dependency-audit job is advisory (`continue-on-error`) until the
Dependabot backlog clears. Enable branch protection on `main` requiring
the `CI success` aggregate check after the first green CI run. Weekly
Dependabot PRs: [`.github/dependabot.yml`](.github/dependabot.yml).

By contributing, you agree your code is licensed under the
[MIT License](LICENSE).
