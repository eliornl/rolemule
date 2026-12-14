# RoleMule — E2E Test Suite

End-to-end browser tests using [Playwright](https://playwright.dev/).

**1,259 tests (chromium project, incl. setup) · 29 spec files + `global.setup.ts` · all projects: 6,293** — counts rot; truth is always `npx playwright test --list`.

---

## Quick Start

```bash
cd e2e
npm install
npx playwright install chromium   # first time only

# PR smoke gate (what CI runs — 33 @smoke tests, ~15 s)
npm run test:smoke:ci

# Full chromium suite, live mode (webServer auto-starts the app on the
# test DB; ~10 min). No venv/PATH setup needed — webServer prefers ../venv.
npx playwright test --project=chromium

# Mocked mode against a manually started server (TESTING=true):
CI=1 SKIP_SERVER=1 npx playwright test --project=chromium

# Headed / UI mode
npm run test:headed
npm run test:ui
```

Server notes:
- `webServer` auto-starts uvicorn with `TESTING=true` on `data/test.db`
  (never the dev DB) unless `SKIP_SERVER=1`. `REUSE_DEV_SERVER=1` reuses a
  running dev server (must also be `TESTING=true`).
- Stale-token trap: `global.setup.ts` reuses its auth file for 1 hour.
  If you switch databases (dev ↔ test), delete `playwright/.auth/` first.

## How the suite is gated

| Gate | Command | Where |
|------|---------|-------|
| PR smoke | `tests/smoke.spec.ts --grep @smoke --project=chromium` (33 tests) | `.github/workflows/ci.yml` (`npm run test:smoke:ci`) |
| Nightly full | all chromium + extension project | `.github/workflows/e2e-nightly.yml` (daily 03:17) |
| Weekly browsers | `@smoke` on firefox/webkit/mobile-chrome/mobile-safari | `.github/workflows/e2e-weekly-browsers.yml` (Mon 04:23) |

## Modes

- **Mocked** (`SMOKE=1` or `SKIP_SERVER=1`): `isMockedE2E` — fake 3-part JWT,
  `utils/api-mocks.ts` intercepts `/api/v1/**` and a LIFO 404 guard blocks
  unmocked calls. Routes must be registered **before** `goto`.
- **Live** (default): real uvicorn + seeded user from `global.setup.ts`;
  `setupAllMocks` then only mocks workflow/tools. Many specs register their
  own route mocks and run in both modes; `auth.spec.ts`, `profile.spec.ts`,
  `tools.spec.ts`, `workflow.spec.ts` are live-only (real registration).
- `@smoke`/`@live` tags exist only in `smoke.spec.ts`. Run smoke via the
  grep form — bare `SMOKE=1 … tests/smoke.spec.ts` also collects `@live`.

## Spec map (29 files)

| File | Covers |
|------|--------|
| `smoke.spec.ts` | PR gate (@smoke) + live-server smoke (@live) |
| `landing.spec.ts` | Landing sections/showcase, public pages, 404 |
| `auth-pages.spec.ts` | Login/register/forgot/reset/verify structure + validation (mocked) |
| `auth-complete.spec.ts` | Google OAuth gating + exchange-code, email verification, lockout (mocked) |
| `auth.spec.ts` | Live registration/login/logout (real DB) |
| `dashboard-pages.spec.ts` | Dashboard home, settings, tools nav/forms, **status/delete actions**, **tool submit→output renders** |
| `dashboard.spec.ts` | Live dashboard nav/onboarding/content |
| `application-detail.spec.ts` | 10 tabs structure/header/sub-tabs (mocked) |
| `on-demand-tabs.spec.ts` | CV Optimizer / Mock Session / Hiring Outreach flows, workflow gate continue, cover/resume regenerate (incl. 429-clears-content) |
| `interview-prep.spec.ts` | Standalone Interview Prep page (mocked) |
| `profile-setup.spec.ts` | Profile wizard steps 0–5 (mocked) |
| `profile.spec.ts` | Live profile setup/settings |
| `journey.spec.ts` | Multi-step journeys incl. Settings AI Setup provider autosave payload |
| `onboarding.spec.ts` | Onboarding tour v2.0 suppression/steps |
| `keyboard-nav.spec.ts` / `accessibility.spec.ts` | Keyboard + ARIA sweeps |
| `tools.spec.ts` | Live career-tools forms |
| `workflow.spec.ts` / `workflow-mocked.spec.ts` | Live workflow + mocked new-application form fields |
| `file-upload.spec.ts` | Resume/JD upload accept/reject (mocked) |
| `api-validation.spec.ts` | API error/auth response shapes |
| `error-handling.spec.ts` / `security.spec.ts` / `rate-limit.spec.ts` | 401/403/429/500 handling, XSS/CSP, rate-limit no-crash (429s really submitted) |
| `form-edge-cases.spec.ts` | Unicode/boundary/special-char form inputs |
| `performance.spec.ts` | Live load-timing assertions (known load-sensitive) |
| `websocket.spec.ts` | WS-adjacent navigation + cross-tab auth storage |
| `visual-regression.spec.ts` | Page *structure* at viewports (no screenshots — baselines deleted in cleanup) |
| `extension.spec.ts` | Real Chromium extension load + popup login view (**extension project only**) |

Mock layer: `utils/api-mocks.ts` (`setupAuth`, `setupAllMocks`,
`setupOnDemandMocks` for CV/Mock/Outreach). Mock shapes mirror the Pydantic
models in `api/*.py` — when you change a response model, update the mock.

## Explicitly NOT in E2E (covered by pytest instead)

- PAT token lifecycle, admin positive paths + maintenance toggle:
  `tests/test_api/test_auth_tokens.py`, `test_admin*.py` (admin endpoints
  are API-only; there is no `/admin` page).
- Extension submit/autofill behaviour: `tests/test_api/test_extension_autofill*.py`.
- API-level logic for CV/Mock/Outreach: `test_cv_optimizer.py`,
  `test_mock_interview.py`, `test_hiring_outreach.py`. E2E covers their
  browser-side render/poll/download flows (`on-demand-tabs.spec.ts`).

## Conventions (see `.claude/rules/e2e-testing.mdc`)

- Auth/mocks before `goto`, always. Mocked JWT must be 3-part.
- Prefer visibility waits over `waitForTimeout` (still ~240 legacy sleeps —
  don't add new ones). Clicks that race JS delegation wiring: retry-click
  via `expect(...).toPass()` around click+visibility.
- Array-typed mock fields must be real arrays or render throws → `showError()`.
- One canonical copy of `/dashboard/history` 404: `dashboard-pages.spec.ts`.
