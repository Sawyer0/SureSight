"""Reject session-scoped PostgreSQL state in runtime query sources."""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNTIME_ROOTS = (ROOT / "packages" / "suresight_core", ROOT / "services")
SQL_START = re.compile(r"\b(?:select|insert|update|delete|with|begin|set|listen)\b", re.I)
SESSION_ADVISORY = re.compile(r"\bpg_(?:try_)?advisory_(?:lock|unlock)\s*\(", re.I)
LISTEN = re.compile(r"\bLISTEN\b", re.I)
SESSION_SET = re.compile(r"(?:^|;)[ \t\r\n]*SET[ \t]+(?!LOCAL\b)", re.I)
SQL_COMMENT = re.compile(r"--[^\n]*|/\*.*?\*/", re.S)
SQL_LITERAL = re.compile(r"'(?:''|[^'])*'")


def _query_literals(path: Path) -> list[str]:
    if path.suffix == ".sql":
        return [path.read_text(encoding="utf-8")]
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and SQL_START.search(node.value)
    ]


def violations_in_sql(source: str) -> list[str]:
    source = SQL_COMMENT.sub(" ", source)
    source = SQL_LITERAL.sub(" ", source)
    failures: list[str] = []
    for pattern, label in (
        (SESSION_ADVISORY, "session-scoped advisory lock"),
        (LISTEN, "LISTEN session notification"),
        (SESSION_SET, "session-scoped SET; use SET LOCAL or role configuration"),
    ):
        if pattern.search(source):
            failures.append(label)
    return failures


def scan_violations(roots: tuple[Path, ...] = RUNTIME_ROOTS) -> list[str]:
    failures: list[str] = []
    for root in roots:
        for path in sorted((*root.rglob("*.py"), *root.rglob("*.sql"))):
            relative = path.relative_to(ROOT).as_posix()
            if "/alembic/versions/" in relative:
                continue
            for label in violations_in_sql("\n".join(_query_literals(path))):
                failures.append(f"{relative}: {label}")
    return failures


def main() -> int:
    failures = scan_violations()
    if failures:
        print("PgBouncer session-state check failed:", file=sys.stderr)
        print("\n".join(failures), file=sys.stderr)
        return 1
    print("PgBouncer session-state check passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
