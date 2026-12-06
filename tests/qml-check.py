#!/usr/bin/env python3
"""Verify QML files with qmllint and check for hover-coupled ToolTip bindings."""

from __future__ import annotations

import os
import pathlib
import re
import shutil
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
STUB_DIR = ROOT / "tests" / "qmllint"

HOVER_PRIMITIVES = {"hovered", "containsMouse", "cursorFraction", "mouseX", "mouseY"}

CPP_STUB_PAIRS = [
    (SRC / "graph.h", STUB_DIR / "Hopview" / "Graphics" / "GraphView.qml"),
    (SRC / "localreceiver.h", STUB_DIR / "Hopview" / "Graphics" / "LocalReceiver.qml"),
]


def find_qmllint() -> str:
    candidates = [
        os.environ.get("QMLLINT", ""),
        shutil.which("qmllint") or "",
        shutil.which("qmllint6") or "",
        "/usr/lib/qt6/bin/qmllint",
    ]
    for candidate in candidates:
        if candidate and pathlib.Path(candidate).is_file():
            return candidate
    raise SystemExit("qmllint not found; install qt6-declarative-dev-tools or set QMLLINT.")


def strip_comments_and_strings(source: str) -> str:
    """Replace comments and string contents with spaces while keeping line numbers intact."""
    out: list[str] = []
    i = 0
    n = len(source)
    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""
        if ch == "/" and nxt == "/":
            while i < n and source[i] != "\n":
                out.append(" ")
                i += 1
        elif ch == "/" and nxt == "*":
            out.append("  ")
            i += 2
            while i < n and not (source[i] == "*" and i + 1 < n and source[i + 1] == "/"):
                out.append("\n" if source[i] == "\n" else " ")
                i += 1
            if i < n:
                out.append("  ")
                i += 2
        elif ch in ('"', "'"):
            quote = ch
            out.append(quote)
            i += 1
            while i < n and source[i] != quote:
                if source[i] == "\\" and i + 1 < n:
                    out.append("  ")
                    i += 2
                else:
                    out.append("\n" if source[i] == "\n" else " ")
                    i += 1
            if i < n:
                out.append(quote)
                i += 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def identifiers(expr: str) -> set[str]:
    return set(re.findall(r"\b[A-Za-z_][A-Za-z0-9_]*\b", expr))


def find_hover_tainted_properties(cleaned: str) -> set[str]:
    prop_bindings: dict[str, set[str]] = {}
    for match in re.finditer(
        r"\b(?:readonly\s+)?property\s+(?:[A-Za-z_][A-Za-z0-9_<>.]*)\s+([A-Za-z_][A-Za-z0-9_]*)\s*:\s*([^\n;]+)",
        cleaned,
    ):
        prop_bindings.setdefault(match.group(1), set()).update(identifiers(match.group(2)))

    tainted = set(HOVER_PRIMITIVES)
    changed = True
    while changed:
        changed = False
        for prop, refs in prop_bindings.items():
            if prop not in tainted and (refs & tainted):
                tainted.add(prop)
                changed = True
    return tainted


CONTINUATION_START = re.compile(r"^(?:\+|\?|:|&&|\|\||\.)")
CONTINUATION_END = re.compile(r"(?:\+|\?|:|&&|\|\||\.)\s*$")


def split_top_level_statements(body: str) -> list[tuple[int, str]]:
    """Split a QML object body into top-level statements with 0-based char offsets."""
    statements: list[tuple[int, str]] = []
    depth_brace = 0
    depth_paren = 0
    depth_bracket = 0
    start = 0
    can_continue = False

    def emit(offset: int, chunk: str, sep: str) -> None:
        nonlocal can_continue
        if chunk:
            if (
                statements
                and can_continue
                and (CONTINUATION_START.match(chunk) or CONTINUATION_END.search(statements[-1][1]))
            ):
                prev_offset, prev_chunk = statements[-1]
                statements[-1] = (prev_offset, f"{prev_chunk}\n{chunk}")
            else:
                statements.append((offset, chunk))
            can_continue = sep == "\n"
        elif sep == ";":
            can_continue = False

    for i, ch in enumerate(body):
        if ch == "{":
            depth_brace += 1
        elif ch == "}":
            depth_brace = max(0, depth_brace - 1)
        elif ch == "(":
            depth_paren += 1
        elif ch == ")":
            depth_paren = max(0, depth_paren - 1)
        elif ch == "[":
            depth_bracket += 1
        elif ch == "]":
            depth_bracket = max(0, depth_bracket - 1)
        elif ch in ("\n", ";") and depth_brace == 0 and depth_paren == 0 and depth_bracket == 0:
            emit(start, body[start:i].strip(), ch)
            start = i + 1
    emit(start, body[start:].strip(), "")
    return statements


def check_tooltip_bindings(path: pathlib.Path) -> list[str]:
    source = path.read_text(encoding="utf-8")
    cleaned = strip_comments_and_strings(source)
    tainted = find_hover_tainted_properties(cleaned)

    errors: list[str] = []
    stack: list[int] = []
    blocks: list[tuple[int, int]] = []
    for i, ch in enumerate(cleaned):
        if ch == "{":
            stack.append(i)
        elif ch == "}" and stack:
            blocks.append((stack.pop(), i))

    for open_idx, close_idx in blocks:
        body = cleaned[open_idx + 1 : close_idx]
        visible_line: int | None = None
        text_binding: tuple[int, str] | None = None
        for rel_offset, stmt in split_top_level_statements(body):
            m = re.match(r"^(?:[A-Za-z_][A-Za-z0-9_]*\.)?ToolTip\.(visible|text)\s*:\s*(.+)$", stmt, re.S)
            if not m:
                continue
            line_no = cleaned.count("\n", 0, open_idx + 1 + rel_offset) + 1
            if m.group(1) == "visible":
                visible_line = line_no
            else:
                text_binding = (line_no, m.group(2))
        if visible_line is not None and text_binding is not None:
            text_line, text_expr = text_binding
            hits = sorted(identifiers(text_expr) & tainted)
            if hits:
                names = ", ".join(f"'{h}'" for h in hits)
                label = str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else str(path)
                errors.append(
                    f"{label}:{text_line}: ToolTip.text depends on hover-driven state {names} "
                    f"alongside ToolTip.visible (line {visible_line}). Qt captures ToolTip.text when a tooltip's "
                    f"delay starts, so coupled bindings can open with stale or empty text. Keep ToolTip.text "
                    f"independent of hover state, or call ToolTip.show(text) / ToolTip.hide() explicitly."
                )
    return errors


def check_stub_sync() -> list[str]:
    errors: list[str] = []
    for header, stub in CPP_STUB_PAIRS:
        cpp_props = set(re.findall(r"Q_PROPERTY\s*\(\s*[^)]+?\s+([A-Za-z_][A-Za-z0-9_]*)\s+READ\b", header.read_text(encoding="utf-8")))
        stub_props = set(re.findall(r"\b(?:readonly\s+)?property\s+[A-Za-z_][A-Za-z0-9_]*\s+([A-Za-z_][A-Za-z0-9_]*)\b", stub.read_text(encoding="utf-8")))
        missing = sorted(cpp_props - stub_props)
        extra = sorted(stub_props - cpp_props)
        if missing or extra:
            errors.append(
                f"{stub.relative_to(ROOT)} is out of sync with {header.relative_to(ROOT)}: "
                f"missing={missing}, extra={extra}. Update the qmllint stub to match Q_PROPERTY declarations."
            )
    return errors


def main(argv: list[str]) -> int:
    files = [pathlib.Path(p).resolve() for p in argv] if argv else sorted(SRC.glob("*.qml"))
    errors = check_stub_sync()
    for path in files:
        errors.extend(check_tooltip_bindings(path))

    qmllint = find_qmllint()
    cmd = [qmllint, "-I", str(STUB_DIR), "--unqualified", "disable", "-W", "0", *[str(f) for f in files]]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        output = (result.stdout + result.stderr).strip()
        if output:
            errors.append(output)
        else:
            errors.append(f"qmllint exited with status {result.returncode}")

    if errors:
        for err in errors:
            print(err, file=sys.stderr)
        return 1

    print(f"QML checks passed ({len(files)} file(s)).")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
