#!/usr/bin/env bash
# Enforce RoleMule security and style conventions that are easy to grep.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

# rg is preinstalled on GitHub runners. Guard anyway: inside `if rg ...`
# a missing/failing rg reads as "no match" and would pass vacuously.
if ! command -v rg >/dev/null 2>&1; then
  echo "::error title=ripgrep missing::Install ripgrep to run the security grep checks."
  exit 1
fi

fail=0

check_absent() {
  local label="$1"
  local pattern="$2"
  shift 2
  if rg -n --glob '*.py' "$pattern" "$@" >/dev/null 2>&1; then
    echo "::error title=${label}::Found forbidden pattern: ${pattern}"
    rg -n --glob '*.py' "$pattern" "$@" || true
    fail=1
  fi
}

check_absent "No bare HTTPException" 'raise HTTPException' api agents utils workflows
check_absent "No silent except pass" 'except Exception:\s*pass' api agents utils workflows

if rg -n 'onclick=|onchange=' ui --glob '*.html' >/dev/null 2>&1; then
  echo "::error title=No inline handlers::Found onclick= or onchange= in HTML templates"
  rg -n 'onclick=|onchange=' ui --glob '*.html' || true
  fail=1
fi

if rg -n 'style="' ui --glob '*.html' >/dev/null 2>&1; then
  echo "::error title=No inline styles::Found style=\" in HTML templates (CSP blocks inline styles)"
  rg -n 'style="' ui --glob '*.html' || true
  fail=1
fi

if rg -n 'window\.confirm\(' ui/src --glob '*.ts' >/dev/null 2>&1; then
  echo "::error title=No native dialogs::Use window.showConfirm() instead of window.confirm()"
  rg -n 'window\.confirm\(' ui/src --glob '*.ts' || true
  fail=1
fi

# No lookbehind: ripgrep's default regex engine cannot compile it (the
# check used to fail silently and always pass). `(^|[^.\w])` excludes
# `word.alert(` / `xalert(` while still catching bare `alert(`.
if rg -n '(^|[^.\w])alert\(' ui/src --glob '*.ts' >/dev/null 2>&1; then
  echo "::error title=No native dialogs::Use notify() / showNotification() instead of alert()"
  rg -n '(^|[^.\w])alert\(' ui/src --glob '*.ts' || true
  fail=1
fi

if [[ "$fail" -ne 0 ]]; then
  exit 1
fi

echo "Security grep checks passed."
