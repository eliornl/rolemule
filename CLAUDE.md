# RoleMule — Claude Code Rules Index

**Product name:** RoleMule (pip package `rolemule`; repo folder: `applypilot`).

All detailed rules live in `.claude/rules/` (Cursor: `.cursor/rules/` symlink → same files; `.cursorrules` is only a pointer here). Read the relevant file(s) **before** working in that area. Never load all files — only pull what the task needs. **Each fact has exactly one canonical home** (named in the file that owns it); other files link, never restate. When a rule and code disagree, code wins — fix the rule in the same change.

---

## Rule Files

| File | Read when... |
|------|-------------|
| `.claude/rules/rolemule-core.mdc` | any task — error system (`APIError`/`CFG_6001`/`RES_3002`), dedupe invariants, `get_session()` background tasks, route prefixes, workflow-failure invariant |
| `.claude/rules/python-conventions.mdc` | writing or editing any Python file |
| `.claude/rules/database-patterns.mdc` | models, schema versioning (`models/schema_version.py`, no alembic), mutable JSON columns, soft delete, upserts |
| `.claude/rules/auth-patterns.mdc` | auth endpoints, JWT/PAT, revocation (fail-closed), lockout, enumeration/timing, LocalKV auth keys |
| `.claude/rules/security-python.mdc` | XSS sanitization, file uploads (magic bytes, bounded read), SSRF reality, error safety |
| `.claude/rules/codeql-security-scanning.mdc` | CodeQL/CI gates, ruff pin, query-filters, Pydantic v2 validators, JS decode split, test keys |
| `.claude/rules/security-middleware.mdc` | headers/CSP (canonical), CORS, global rate limiting, middleware stack, maintenance mode |
| `.claude/rules/settings-and-env.mdc` | settings access, secrets auto-generation, validators, 9-provider invariants (values in code — no dump here) |
| `.claude/rules/llm-integration.mdc` | BYOK resolver (canonical), grounding matrix, streaming, thinking minimization, timeouts/tokens |
| `.claude/rules/agent-patterns.mdc` | LangGraph workflow agents, two-phase background pattern (canonical), degraded≠failed, Company Research |
| `.claude/rules/interview-prep-feature.mdc` | Interview Prep tab — guard order, lock/cache TTLs (diffs only) |
| `.claude/rules/mock-interview-feature.mdc` | Practice/Mock Session — guard order, turn-500 vs debrief-swallow asymmetry |
| `.claude/rules/hiring-outreach-feature.mdc` | Hiring Outreach tab — schema/normalizers, grounding GLM-off |
| `.claude/rules/cv-optimizer-feature.mdc` | CV Optimizer loop, export fallback/error map, ownership-before-cache |
| `.claude/rules/career-tools.mdc` | 6 career tools — `CareerToolAgent` contract, request flow, prompt invariants (schemas in `api/tools.py`) |
| `.claude/rules/caching-redis.mdc` | in-process LocalKV (no Redis server), TTLs/keys, stampede + generating locks, rate-limit mechanism |
| `.claude/rules/websocket-patterns.mdc` | WS endpoints/auth (JWT+PAT), limits, envelope/message types, send semantics |
| `.claude/rules/logging-patterns.mdc` | `StructuredLogger`, `sanitize_log_value()`/`mask_email()` (canonical), `exc_info`, duplicate-log prevention |
| `.claude/rules/google-oauth.mdc` | OAuth exchange-code flow, link/unlink, anti-takeover block, open-redirect rules |
| `.claude/rules/email-and-misc-utils.mdc` | EmailService (SMTP), resume parser, BYOK encryption mechanics |
| `.claude/rules/frontend-js-strict.mdc` | any `ui/src/**/*.ts` — shared helper imports (canonical), delegation, decode rules, profile-setup invariants |
| `.claude/rules/landing-page.mdc` | landing sections/showcase, animations, **`site/` Pages mirror sync** |
| `.claude/rules/dashboard-home.mdc` | dashboard list — EXISTS visibility, stats formula, single-flight, WS/toast dedupe |
| `.claude/rules/ui-application-detail.mdc` | application detail — 10 tabs, module map, header/company invariants, generate-vs-regenerate |
| `.claude/rules/accessibility.mdc` | WCAG — current-state landmarks/headings + known-debt list, aria patterns |
| `.claude/rules/analytics-consent-onboarding.mdc` | Onboarding tour init (`analytics-consent-onboarding.mdc`; analytics/consent removed) |
| `.claude/rules/chrome-extension.mdc` | extension — both submit paths, extraction/LinkedIn, autofill, dev/prod toggle |
| `.claude/rules/adding-new-features.mdc` | checklists: endpoint, DB column, workflow agent, on-demand feature, preference |
| `.claude/rules/settings-page.mdc` | settings tabs/deep-links, AI Setup pointers, three auto-save timers |
| `.claude/rules/frontend-build-pipeline.mdc` | Vite/esbuild pipeline, `tsconfig.ci.json` gate, `asset_url()` fallback |
| `.claude/rules/cli.mdc` | CLI commands/helpers (`require_client`, `make_client` auth exception), PAT, parity non-goals, `serve` + pip packaging |
| `.claude/rules/mobile-responsive.mdc` | breakpoint ladder, 4 navbar variants, tab-bar variants |
| `.claude/rules/unit-testing.mdc` | pytest suites (collect command, no frozen counts), CI coverage gate, fixtures, live-server split |
| `.claude/rules/e2e-testing.mdc` | Playwright — run modes/webServer, mocked-vs-live auth branching, unmocked-404 guard |

---

## Non-Negotiables (always true — detail in the canonical file linked)

1. **Never bare `HTTPException`** — `APIError`/factories (`rolemule-core.mdc`).
2. **Nested JSON mutations need `flag_modified()`**; top-level assignment auto-tracks (`database-patterns.mdc`).
3. **Background tasks: `get_session()`** (not request-scoped `get_database()`), `report_exception` + `exc_info=True` on top-level except (`rolemule-core.mdc`).
4. **`asyncio.wait_for()` around non-streaming executor LLM calls** (provider-owned; streaming excepted — `llm-integration.mdc`).
5. **Logging: `%s` + `sanitize_log_value()`**, never f-strings with dynamic data, never wrap `%d/%f` args; `logger.error` in `except` ⇒ `exc_info=True` (`logging-patterns.mdc`).
6. **`secrets`, never `random`, for tokens/codes/state** (`auth-patterns.mdc`).
7. **Never a JWT in a redirect URL** — exchange-code pattern; WS `?token=` is the only exception (`google-oauth.mdc`).
8. **No user-existence hints** from unauthenticated endpoints — identical generic responses (`auth-patterns.mdc`).
9. **`check_account_lockout()` returns a tuple — always unpack** (`auth-patterns.mdc`).
10. **`ENCRYPTION_KEY`/`secrets.json` backed up with DB**; rotate `JWT_SECRET` only with it safe (`settings-and-env.mdc`).
11. **`DEBUG=false` in any shared environment** (`settings-and-env.mdc`).
12. **Templates: `asset_url()`, never hardcoded `/static/js|css`** (`frontend-build-pipeline.mdc`).
13. **No `style="..."`, nonce on every inline `<script>/<style>`, no JS-injected `<style>`** (CSP — `security-middleware.mdc`).
14. **No native `confirm/alert/prompt`** — `showConfirm()` (`frontend-js-strict.mdc`).
15. **Gemini thinking minimized** per provider code (not always `thinking_budget=0`) (`llm-integration.mdc`); **`google-generativeai` never re-added** — `google-genai` only.
16. **`escapeHtml()` decodes `&amp;` first; `.textContent` uses `decodeEntities()`** (`frontend-js-strict.mdc`).
17. **No specific job-site names in user-facing text** — "any job site / company careers pages".
18. **Never commit `AIzaSy…` dummy keys** — `tests/gemini_test_keys.DUMMY_GEMINI_API_KEY` (`codeql-security-scanning.mdc`); Pydantic v2 `@field_validator` + module-level functions.
19. **Required numeric fields: never reject `0` by truthiness** (`database-patterns.mdc`).
20. **SQLite/LocalKV era truths:** no Redis server, no alembic, no PostgreSQL — shims/mechanics owned by `caching-redis.mdc` + `database-patterns.mdc`; don't reintroduce server-era instructions.
