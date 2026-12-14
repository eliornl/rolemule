# Releasing RoleMule

Maintainer-only. One annotated tag publishes everything; if any gate is red, nothing ships.

## Versioning

- Semantic Versioning. **Canonical version** is `[project].version` in `pyproject.toml`.
- Every other version site is a mirror — never bump by hand, use the script:

  | Mirror | Notes |
  |--------|-------|
  | `config/settings.py` (`app_version`) | shown in-app |
  | `ui/package.json` + `ui/package-lock.json` (root `version`) | frontend package |
  | `extension/manifest.json` | base `X.Y.Z` only (Chrome rule; no prerelease suffix) |
  | `extension/popup/popup.html`, `extension/README.md` | displayed version |
  | `ui/index.html`, `site/index.html` | `softwareVersion` + footer (landing mirror) |

- `CHANGELOG.md`: write entries under `## [Unreleased]` as work merges; rename the heading at release time.

## Release steps

1. Make sure `main` CI is green (**CI success**).
2. Bump every site in one go:

   ```bash
   python scripts/release_version.py set X.Y.Z   # e.g. set 3.1.0
   ```

3. In `CHANGELOG.md`, rename `## [Unreleased]` → `## [X.Y.Z] - YYYY-MM-DD`, finish the notes, and add a fresh empty `## [Unreleased]` above it.
4. Verify: `make release-check` (or `python scripts/release_version.py check`) must be clean.
5. Commit and tag — push the tag only:

   ```bash
   git commit -am "chore(release): X.Y.Z"
   git tag -a vX.Y.Z -m "RoleMule X.Y.Z"
   git push origin vX.Y.Z
   ```

## What the tag triggers (`.github/workflows/release.yml`)

| Job | Gate / output |
|-----|---------------|
| `version` | Fails fast unless tag == canonical version == all mirrors, with a `CHANGELOG.md` section for it |
| `test` | Coverage suite (`scripts/ci_python_tests.sh`, ≥97%), ruff + rules drift, security grep, CLI tests |
| `frontend` | Typecheck, Vitest, production build (Node 26 — same as the Docker image) |
| `e2e` | Playwright `@smoke` gate (unconditional on tags) |
| `docker-smoke` | Image build + `scripts/selfhost_smoke.sh` |
| `publish` | Multi-arch GHCR image (`X.Y.Z`, `X.Y`, `latest` on stable) with provenance + SBOM, plus a GitHub Release whose notes come from `CHANGELOG.md`, attaching `docker-compose.yml` and the extension zip |
| `pypi` | Wheel + sdist, smoke-installed (CLI runs, frontend assets present), then published via trusted publishing — only when enabled (below), never for prereleases |

Prerelease tags (`vX.Y.Z-rc.N`): no `latest` Docker tag, GitHub Release marked prerelease, PyPI skipped.

## One-time PyPI setup

Until this is done the `pypi` job skips and `make package` + manual upload remains the path:

1. On PyPI, add a trusted publisher for project `rolemule`: owner `eliornl`, repo `rolemule`, workflow `release.yml`.
2. In GitHub **Settings → Secrets and variables → Actions → Variables**, set `PYPI_ENABLED=true`.

## Rollback

- **Tag pushed, nothing published yet:** delete the tag (`git tag -d vX.Y.Z && git push origin :vX.Y.Z`), fix, re-tag.
- **GHCR image bad:** delete the bad tags under the package's versions, fix, and re-run the workflow on a new patch tag (`latest`/`X.Y` follow the newest stable run).
- **PyPI bad:** versions are immutable — yank the release on PyPI, bump the patch version, re-release. Never reuse a published version number.
