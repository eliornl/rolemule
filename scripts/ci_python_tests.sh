#!/usr/bin/env bash
# Canonical in-process Python test run (CI coverage gate) — single source
# called by ci.yml and release.yml. Add new root in-process test files HERE
# only. NOT `pytest tests/`: collecting the tests/ package loads
# test_cli/conftest.py (typer, absent from server-only requirements.txt)
# even when ignored. Live-server root files are excluded by omission.
# See .claude/rules/unit-testing.mdc.
set -euo pipefail

# Prefer the project venv when present (local `make test`); CI installs into
# the setup-python environment and has no venv/ dir, so fall back to PATH.
if [ -x venv/bin/python ]; then
  PYTEST=(venv/bin/python -m pytest)
elif [ -x venv/Scripts/python.exe ]; then
  PYTEST=(venv/Scripts/python.exe -m pytest)
else
  PYTEST=(pytest)
fi

"${PYTEST[@]}" tests/test_agents/ tests/test_api/ tests/test_utils/ tests/test_workflows/ \
  tests/test_cv_html_normalize.py tests/test_cv_docx_export.py tests/test_cv_odt_export.py \
  tests/test_gemini_api_key_format.py tests/test_security.py tests/test_db_migrations.py \
  tests/test_frontend_assets.py \
  -q --cov=. --cov-report=term-missing --cov-report=xml:coverage.xml \
  --cov-config=.coveragerc --cov-fail-under=97 --override-ini="addopts="
