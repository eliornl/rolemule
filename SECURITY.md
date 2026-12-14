# Security Policy

RoleMule is a self-hosted app handling authentication, profiles, resume
uploads, and encrypted BYOK API keys. Security fixes land on the latest
release (3.0.0) on `main`; older tags and forks are not supported —
upgrade to `main` before reporting.

## Reporting a vulnerability

**Do not open a public GitHub issue.**

1. **[GitHub Security Advisories](https://github.com/eliornl/rolemule/security/advisories/new)** (preferred), or
2. message the maintainer privately via their [GitHub profile](https://github.com/eliornl).

Include: summary and impact, affected area (route/page/extension/agent),
minimal reproduction steps from a clean install, environment (OS, Docker
vs. local, browser, config with secrets redacted), and a proof of concept
(requests/screenshots, personal data and keys redacted).

We aim to acknowledge within a few business days, assess severity, ship a
fix for confirmed issues as soon as practicable, and credit reporters who
wish to be named. Good-faith research following this policy (private
disclosure, no data destruction, minimal access, no public disclosure
before a fix) will not be pursued legally.

## Scope

**In scope:** authentication/authorization/session handling, JWT validation
and token revocation, account lockout, BYOK key encryption/storage/
transmission, file-upload validation, XSS/CSRF/SSRF/injection/path
traversal in the web app or extension, data-directory exposure or privilege
escalation, CSP/CORS/middleware misconfiguration with demonstrable impact,
rate-limit bypass with security impact.

**Out of scope** (unless chained with an in-scope issue): missing headers
with no exploitable impact, DoS requiring unrealistic resources, issues
in third-party AI providers (report to the vendor), social engineering or
physical access, vulnerabilities already fixed upstream.

## Self-hoster checklist

- Keep `DEBUG=false` in any shared or production environment.
- `JWT_SECRET`/`ENCRYPTION_KEY` auto-generate into `<data>/secrets.json`;
  back that file up with the database. Rotate `JWT_SECRET` only with
  `ENCRYPTION_KEY` safe — rotating JWT without it corrupts stored BYOK keys.
- Don't commit `.env` files; don't expose the app without TLS + reverse proxy.
- Overrides: [`.env.local.example`](.env.local.example).

## Automated checks on `main`

CodeQL (Python + TS/JS, [config](.github/codeql/codeql-config.yml)),
secret scanning, Dependabot alerts/updates, ruff + security grep and
conditional E2E smoke in [`ci.yml`](.github/workflows/ci.yml). Run
`ruff check .` locally before pushing. See [CONTRIBUTING.md](CONTRIBUTING.md).
