#!/usr/bin/env python3
"""Enforce RAII SQLite transactions via hopview_sql::Transaction / OptionalTransaction."""

from __future__ import annotations

import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
ALLOWED_FILES = {SRC / "sqlhelpers.h"}

AUTOCOMMIT_RE = re.compile(r"\bsqlite3_get_autocommit\b")
RAW_TX_SQL_RE = re.compile(
    r"(?:"
    r"\bSAVEPOINT\s+[A-Za-z_][A-Za-z0-9_]*\b"
    r"|\bRELEASE\s+SAVEPOINT\s+[A-Za-z_][A-Za-z0-9_]*\b"
    r"|(?:^|;)\s*RELEASE\s+[A-Za-z_][A-Za-z0-9_]*\s*(?:;|$)"
    r"|\bROLLBACK\s+TO\b"
    r"|\bBEGIN\s+(?:IMMEDIATE|DEFERRED|EXCLUSIVE|TRANSACTION)\b"
    r"|\b(?:COMMIT|END|ROLLBACK)\s+TRANSACTION\b"
    r"|(?:^|;)\s*(?:BEGIN|COMMIT|ROLLBACK)\s*(?:;|$)"
    r")",
    re.IGNORECASE,
)


def scan_cpp(source: str) -> tuple[list[tuple[int, str]], str]:
    """Return (string_literals_with_line, code_without_comments_or_strings)."""
    literals: list[tuple[int, str]] = []
    code: list[str] = []
    i = 0
    n = len(source)
    line = 1
    mergeable = False

    def push_literal(start_line: int, content: str) -> None:
        nonlocal mergeable
        if mergeable and literals:
            prev_line, prev_content = literals[-1]
            literals[-1] = (prev_line, prev_content + content)
        else:
            literals.append((start_line, content))
        mergeable = True

    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""

        if ch == "/" and nxt == "/":
            while i < n and source[i] != "\n":
                code.append(" ")
                i += 1
        elif ch == "/" and nxt == "*":
            code.append("  ")
            i += 2
            while i < n and not (source[i] == "*" and i + 1 < n and source[i + 1] == "/"):
                if source[i] == "\n":
                    line += 1
                    code.append("\n")
                else:
                    code.append(" ")
                i += 1
            if i < n:
                code.append("  ")
                i += 2
        elif ch == "R" and nxt == '"':
            start_line = line
            j = i + 2
            while j < n and source[j] != "(" and source[j] != "\n":
                j += 1
            if j < n and source[j] == "(":
                delim = source[i + 2 : j]
                end_marker = ")" + delim + '"'
                end = source.find(end_marker, j + 1)
                if end != -1:
                    content = source[j + 1 : end]
                    push_literal(start_line, content)
                    newlines = source[i : end + len(end_marker)].count("\n")
                    line += newlines
                    code.append("\n" * newlines)
                    i = end + len(end_marker)
                    continue
            code.append(ch)
            mergeable = False
            i += 1
        elif ch == '"':
            start_line = line
            i += 1
            buf: list[str] = []
            while i < n and source[i] != '"':
                if source[i] == "\\" and i + 1 < n:
                    if source[i + 1] == "\n":
                        line += 1
                        code.append("\n")
                    buf.append(source[i : i + 2])
                    i += 2
                else:
                    if source[i] == "\n":
                        line += 1
                        code.append("\n")
                    buf.append(source[i])
                    i += 1
            if i < n:
                i += 1
            push_literal(start_line, "".join(buf))
        elif ch.isdigit() and (i == 0 or not (source[i - 1].isalnum() or source[i - 1] == "_")):
            mergeable = False
            code.append(ch)
            i += 1
            while i < n and (source[i].isalnum() or source[i] in "_'"):
                code.append(source[i])
                i += 1
        elif ch == "'":
            mergeable = False
            code.append(" ")
            i += 1
            while i < n and source[i] != "'":
                if source[i] == "\\" and i + 1 < n:
                    i += 2
                else:
                    if source[i] == "\n":
                        line += 1
                        code.append("\n")
                    i += 1
            if i < n:
                i += 1
        else:
            if ch == "\n":
                line += 1
            if not ch.isspace():
                mergeable = False
            code.append(ch)
            i += 1

    return literals, "".join(code)


def check_file(path: pathlib.Path) -> list[str]:
    if path.resolve() in {p.resolve() for p in ALLOWED_FILES}:
        return []
    source = path.read_text(encoding="utf-8")
    literals, code = scan_cpp(source)
    label = str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else str(path)
    errors: list[str] = []

    for match in AUTOCOMMIT_RE.finditer(code):
        line_no = code.count("\n", 0, match.start()) + 1
        errors.append(
            f"{label}:{line_no}: direct sqlite3_get_autocommit() call outside src/sqlhelpers.h. "
            f"Use hopview_sql::OptionalTransaction instead of hand-rolling nested transaction detection."
        )

    for line_no, text in literals:
        match = RAW_TX_SQL_RE.search(text)
        if match:
            snippet = match.group(0).strip()
            errors.append(
                f"{label}:{line_no}: raw SQLite transaction SQL '{snippet}' outside src/sqlhelpers.h. "
                f"Use hopview_sql::Transaction or hopview_sql::OptionalTransaction so outermost writes "
                f"start BEGIN IMMEDIATE (honoring busy_timeout under WAL) and nested writes roll back via RAII."
            )

    return errors


def main(argv: list[str]) -> int:
    if argv:
        files = [pathlib.Path(p).resolve() for p in argv]
    else:
        files = sorted([*SRC.rglob("*.cpp"), *SRC.rglob("*.h")])

    errors: list[str] = []
    for path in files:
        errors.extend(check_file(path))

    if errors:
        for err in errors:
            print(err, file=sys.stderr)
        return 1

    print(f"SQL transaction checks passed ({len(files)} file(s)).")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
