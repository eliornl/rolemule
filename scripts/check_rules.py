#!/usr/bin/env python3
"""Verify that .claude/rules/*.mdc + CLAUDE.md stay in sync with the code.

Checks (all read-only):
  1. Frontmatter: every rule file has ``description:`` and ``alwaysApply:``.
  2. Index sync: CLAUDE.md routing table lists exactly the files on disk.
  3. Cross-links: every backticked ``*.mdc`` reference resolves to a real rule file.
  4. Paths: backticked file paths (``*.py/.ts/.js/.html/...``) exist somewhere
     in the tree (basename match, dot-directories included).
  5. Symbols: backticked single identifiers (>= 6 chars) exist in code corpus.
  6. Routes: backticked ``/api/...``-style paths appear verbatim in code corpus
     (placeholder-bearing routes like ``/x/{id}`` are skipped, as are absolute
     filesystem paths in prose like ``/tmp/.../`` which are not routes).

Intentional "does not exist" warnings in rules are exempted per-line: a line
containing a negation marker (``does not exist``, ``never``, ``no such``,
``dead``, ``removed``, ``gone``, ``don't``) skips symbol checks for that line.

Exit code 0 = clean, 1 = findings. Usage: python scripts/check_rules.py [ROOT]
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

SKIP_DIRS = {"venv", ".git", "node_modules", "__pycache__", ".mypy_cache", ".ruff_cache"}
CODE_SUFFIXES = {".py", ".ts", ".js", ".html", ".yml", ".yaml", ".toml", ".css", ".json", ".md", ".sh"}
NEGATION_MARKERS = (
    "does not exist",
    "do not exist",
    "never",
    "no such",
    "dead",
    "removed",
    "gone",
    "don't",
    "not exist",
    "non-existent",
    "nonexistent",
    "obsolete",
    "superseded",
    "wrong",
    "no `",
    "there is no",
    "there are no",
)

FILE_TOKEN = re.compile(r"^[\w./-]+\.(?:py|ts|js|html|css|json|toml|yml|yaml|db)$")
SYMBOL_TOKEN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
BACKTICK = re.compile(r"`([^`\n]+)`")


def iter_files(root: Path):
    for path in root.rglob("*"):
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        if path.is_file():
            yield path


def build_indexes(root: Path):
    names: set[str] = set()
    words: set[str] = set()
    corpus_parts: list[str] = []
    word_re = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
    for path in iter_files(root):
        rel = path.relative_to(root)
        if rel.parts and rel.parts[0] == ".claude" and "rules" in rel.parts:
            names.add(path.name)
            continue
        names.add(path.name)
        words.add(path.stem)
        if path.suffix in CODE_SUFFIXES:
            try:
                text = path.read_text(errors="ignore")
            except OSError:
                continue
            words.update(word_re.findall(text))
            # Routes can live in templates/docs too; keep corpus broad but bounded.
            if len(corpus_parts) < 4000:
                corpus_parts.append(text)
    return names, words, "\n".join(corpus_parts)


def check(root: Path) -> list[str]:
    findings: list[str] = []
    rule_files = sorted((root / ".claude" / "rules").glob("*.mdc"))
    names, words, corpus = build_indexes(root)
    rule_names = {p.name for p in rule_files}

    # 1. Frontmatter + collect backticked tokens per line
    docs: dict[str, list[str]] = {}
    for path in rule_files:
        text = path.read_text(errors="ignore")
        docs[path.name] = text.splitlines()
        head = text.split("---", 2)
        frontmatter = head[1] if len(head) > 2 else ""
        for key in ("description:", "alwaysApply:"):
            if key not in frontmatter:
                findings.append(f"{path.name}: frontmatter missing {key}")
    index_path = root / "CLAUDE.md"
    if index_path.is_file():
        docs["CLAUDE.md"] = index_path.read_text(errors="ignore").splitlines()

    # 2. Index sync
    if index_path.is_file():
        table = set(re.findall(r"`\.claude/rules/([\w.-]+\.mdc)`", index_path.read_text(errors="ignore")))
        for name in sorted(rule_names - table):
            findings.append(f"CLAUDE.md: missing table row for {name}")
        for name in sorted(table - rule_names):
            findings.append(f"CLAUDE.md: table row for nonexistent {name}")

    for doc_name, lines in docs.items():
        for lineno, line in enumerate(lines, 1):
            # Markers searched in prose only — a token must not exempt itself
            # (e.g. `nonexistent_symbol_xyz` contains the marker "nonexistent").
            prose = BACKTICK.sub(" TOKEN ", line).replace("*", "").lower()
            negated = any(marker in prose for marker in NEGATION_MARKERS)
            for token in BACKTICK.findall(line):
                tok = token.strip()
                if not tok or " " in tok:
                    continue
                # 3. cross-links
                if tok.endswith(".mdc") and "/" not in tok and tok not in rule_names:
                    findings.append(f"{doc_name}:{lineno}: broken rule link `{tok}`")
                    continue
                # 6. routes (skip placeholder routes)
                if tok.startswith("/") and len(tok) > 3:
                    if any(ch in tok for ch in "{}*<>") or "…" in tok:
                        continue
                    # Absolute filesystem paths in prose (e.g. `/tmp/kev-eval/`,
                    # `/Users/me/...`) are not routes — never flag them.
                    if tok.endswith("/") or re.match(
                        r"^/(?:tmp|home|Users|var|etc|opt|usr|private|root)/", tok
                    ):
                        continue
                    route = tok.strip(".,:;()")
                    if route not in corpus:
                        findings.append(f"{doc_name}:{lineno}: route not found in code `{route}`")
                    continue
                if tok.startswith(("/", "http")):
                    continue
                # 4. file paths
                if FILE_TOKEN.match(tok):
                    # Runtime-generated artifacts (DBs, secrets, checkpoints)
                    # legitimately absent from a fresh checkout.
                    if Path(tok).name in ("secrets.json", "checkpoints.db") or tok.startswith("data/"):
                        continue
                    if Path(tok).name not in names:
                        findings.append(f"{doc_name}:{lineno}: file not found `{tok}`")
                    continue
                # 5. symbols (skip negated warning lines)
                if not negated and SYMBOL_TOKEN.match(tok) and len(tok) >= 6 and not tok.isupper():
                    if tok not in words:
                        findings.append(f"{doc_name}:{lineno}: symbol not found in code `{tok}`")
    return findings


def main(argv: list[str]) -> int:
    root = Path(argv[1]) if len(argv) > 1 else Path(__file__).resolve().parent.parent
    findings = check(root)
    if findings:
        print(f"check_rules: {len(findings)} finding(s):")
        for finding in findings:
            print(f"  {finding}")
        return 1
    print("check_rules: OK — rules, index, links, paths, symbols, routes all resolve.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
