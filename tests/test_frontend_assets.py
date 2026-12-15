"""Vendored FontAwesome subset parity guard.

The woff2 fonts + all.min.css under ui/static/vendor/fontawesome are
subsetted to referenced icons only. An icon referenced in code but
dropped from the subset renders as a blank glyph — silently (e2e
status assertions don't see glyphs). Incident: fa-circle-notch,
used by shared/notify.ts loading state via a template-literal
ternary, was missing from both the CSS rules and the solid cmap.

This test asserts every referenced icon name (including the notify
dynamic values) has a rule in the vendored CSS, for the app/site
bundle and the extension popup bundle. Stdlib only.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

_SIZING = {"fw", "lg", *(f"{n}x" for n in range(1, 11))}

_UI_ROOTS = [
    "ui/src", "ui/dashboard", "ui/auth", "ui/profile", "ui/partials",
    "ui/errors", "ui/legal", "site/index.html",
    "api", "agents", "utils", "workflows", "main.py",
]
_EXT_ROOTS = ["extension/popup", "extension/content", "extension/background"]


def _used_icons(roots: list[str]) -> set[str]:
    used: set[str] = set()
    for root in roots:
        base = ROOT / root
        files = [base] if base.is_file() else base.rglob("*")
        for path in files:
            if not path.is_file() or path.suffix not in {".ts", ".html", ".py", ".js"}:
                continue
            text = path.read_text(errors="ignore")
            used |= set(re.findall(r"\bfa-([a-z0-9][a-z0-9-]*)", text))
    return used - _SIZING


def _defined_icons(css_path: Path) -> set[str]:
    text = css_path.read_text(errors="ignore")
    return {m[3:] for m in re.findall(r"\.(fa-[a-z0-9-]+)\s*[,{:]", text)}


def _notify_dynamic_icons() -> set[str]:
    """Icon names built as `fa-${icon}` in shared/notify.ts (ternary)."""
    text = (ROOT / "ui/src/shared/notify.ts").read_text(errors="ignore")
    start = text.index("const icon =")
    block = text[start : text.index(";", start)]
    names: set[str] = set()
    for literal in re.findall(r"'([^']+)'", block):
        for token in literal.split():
            if token.startswith("fa-"):
                names.add(token[3:])
            elif "-" in token:
                # Bare icon name ('circle-notch fa-spin' first token);
                # unhyphenated literals here are notify-type strings
                # ('error'/'success'), not icons.
                names.add(token)
    return names - _SIZING


def test_app_fontawesome_subset_covers_referenced_icons() -> None:
    used = _used_icons(_UI_ROOTS) | _notify_dynamic_icons()
    defined = _defined_icons(
        ROOT / "ui/static/vendor/fontawesome/css/all.min.css"
    )
    assert used, "icon audit collected nothing — roots/regex broken?"
    assert "circle-notch" in _notify_dynamic_icons()  # audit sees the dynamic case
    missing = sorted(used - defined)
    assert not missing, f"icons referenced but missing from vendored CSS: {missing}"


def test_extension_fontawesome_subset_covers_referenced_icons() -> None:
    used = _used_icons(_EXT_ROOTS)
    defined = _defined_icons(
        ROOT / "extension/popup/vendor/fontawesome/css/all.min.css"
    )
    assert used, "extension icon audit collected nothing"
    missing = sorted(used - defined)
    assert not missing, f"extension icons missing from vendored CSS: {missing}"
