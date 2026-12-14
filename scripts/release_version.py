#!/usr/bin/env python3
"""Release version single source of truth.

Canonical version: ``[project].version`` in ``pyproject.toml``. Every other
site that carries/displays the version is a mirror listed in ``SITES``
below; mirrors are never edited by hand for a bump — use ``set``.

Usage:
  python scripts/release_version.py check [--tag vX.Y.Z]
  python scripts/release_version.py set X.Y.Z
  python scripts/release_version.py notes vX.Y.Z   # CHANGELOG section -> stdout

``check`` runs in CI (lint job) and as the release workflow's first gate.
``check --tag`` additionally requires the pushed tag to match the canonical
version (base version for prereleases) and a CHANGELOG heading for it.
``notes`` extracts that CHANGELOG section for the GitHub release body.
See RELEASING.md.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

SEMVER = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$")

# (path, pattern, expected matches, base-version-only)
# Pattern groups: (prefix, version, suffix). base-version-only sites store
# X.Y.Z without any prerelease suffix (Chrome extension manifest rule).
SITES = [
    ("pyproject.toml", r'(?m)^(version = ")([^"]+)(")', 1, False),
    ("config/settings.py", r'(app_version: str = ")([^"]+)(")', 1, False),
    ("ui/package.json", r'(?m)^(\s*"version": ")([^"]+)(")', 1, False),
    ("ui/package-lock.json", r'("name": "rolemule-frontend",\s*"version": ")([^"]+)(")', 2, False),
    ("extension/manifest.json", r'(?m)^(\s*"version": ")([^"]+)(")', 1, True),
    ("extension/popup/popup.html", r'(<span>v)([\d.]+(?:-[0-9A-Za-z.-]+)?)(</span>)', 1, False),
    ("ui/index.html", r'("softwareVersion": ")([^"]+)(")', 1, False),
    ("ui/index.html", r'(<div class="pm-footer">v)([^<]+)(</div>)', 1, False),
    ("site/index.html", r'("softwareVersion": ")([^"]+)(")', 1, False),
    ("site/index.html", r'(<div class="pm-footer">v)([^<]+)(</div>)', 1, False),
    ("extension/README.md", r'(\*\*v)([\d.]+(?:-[0-9A-Za-z.-]+)?)(\*\*)', 1, False),
]


def base(version: str) -> str:
    return version.split("-", 1)[0]


def read_canonical() -> str:
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    try:
        import tomllib

        return tomllib.loads(text)["project"]["version"]
    except ModuleNotFoundError:  # Python < 3.11 local fallback
        match = re.search(r'(?m)^version = "([^"]+)"', text)
        if not match:
            raise SystemExit("FAIL pyproject.toml: [project].version not found")
        return match.group(1)


def check(tag: str | None = None) -> int:
    canonical = read_canonical()
    if not SEMVER.match(canonical):
        print(f"FAIL pyproject.toml: version {canonical!r} is not valid semver")
        return 1
    ok = True
    for rel, pattern, count, base_only in SITES:
        expected = base(canonical) if base_only else canonical
        found = [m.group(2) for m in re.finditer(pattern, (ROOT / rel).read_text(encoding="utf-8"))]
        if found == [expected] * count:
            print(f"OK   {rel} = {expected}")
        else:
            ok = False
            print(f"FAIL {rel}: found {found or 'no match'}, expected {expected!r} x{count}")
    if tag is not None:
        if not re.match(r"^v\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$", tag):
            print(f"FAIL tag {tag!r}: expected vX.Y.Z[-prerelease]")
            return 1
        tagver = tag[1:]
        exact = tagver == canonical
        if base(tagver) == base(canonical) and (exact or "-" not in canonical):
            print(f"OK   tag {tag} matches canonical {canonical}")
        else:
            ok = False
            print(f"FAIL tag {tag}: canonical version is {canonical}")
        changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        if re.search(rf"(?m)^## \[{re.escape(tagver)}\]", changelog) or re.search(
            rf"(?m)^## \[{re.escape(base(tagver))}\]", changelog
        ):
            print(f"OK   CHANGELOG.md has a [{tagver}] section")
        else:
            ok = False
            print(f"FAIL CHANGELOG.md: no section for {tagver}")
    print(f"canonical version: {canonical} — {'clean' if ok else 'DRIFT FOUND'}")
    return 0 if ok else 1


def set_version(new: str) -> int:
    if not SEMVER.match(new):
        print(f"FAIL {new!r}: expected X.Y.Z[-prerelease]")
        return 1
    changed = 0
    for rel, pattern, count, base_only in SITES:
        target = base(new) if base_only else new
        path = ROOT / rel
        text = path.read_text(encoding="utf-8")
        new_text, n = re.subn(pattern, rf"\g<1>{target}\g<3>", text, count=count)
        if n != count:
            print(f"FAIL {rel}: expected {count} match(es), found {n} — not modified")
            return 1
        if new_text != text:
            path.write_text(new_text, encoding="utf-8")
            changed += 1
            print(f"updated {rel} -> {target}")
    print(f"version set to {new} ({changed} file(s) changed)")
    return check()


def notes(version: str) -> int:
    ver = version[1:] if version.startswith("v") else version
    lines = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8").splitlines()
    start = next((i for i, line in enumerate(lines) if line.startswith(f"## [{ver}]")), None)
    if start is None:
        print(f"no CHANGELOG section for {ver}", file=sys.stderr)
        return 1
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## [")), len(lines))
    body = "\n".join(lines[start + 1 : end]).strip()
    print(body)
    return 0 if body else 1


def main(argv: list[str]) -> int:
    if len(argv) >= 2 and argv[1] == "check":
        tag = argv[argv.index("--tag") + 1] if "--tag" in argv else None
        return check(tag)
    if len(argv) == 3 and argv[1] == "set":
        return set_version(argv[2])
    if len(argv) == 3 and argv[1] == "notes":
        return notes(argv[2])
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
