"""Parse multi-statement PostgreSQL scripts for transactional migrations."""

from __future__ import annotations

import re

_QUOTED_SQL_CONTENT = re.compile(
    r"--[^\r\n]*|/\*.*?\*/|'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|"
    r"(\$(?:[A-Za-z_][A-Za-z_0-9]*)?\$).*?\1",
    re.DOTALL,
)


def _split_unquoted_segment(segment: str, pending: str, statements: list[str]) -> str:
    """Finish statements split by unquoted semicolons and return the remainder."""
    parts = segment.split(";")
    for part in parts[:-1]:
        statement = f"{pending}{part}".strip()
        if statement:
            statements.append(statement)
        pending = ""
    return f"{pending}{parts[-1]}"


def split_sql_statements(script: str) -> list[str]:
    """Split SQL at unquoted semicolons, preserving comments and function bodies."""
    statements: list[str] = []
    pending = ""
    cursor = 0
    for match in _QUOTED_SQL_CONTENT.finditer(script):
        pending = _split_unquoted_segment(script[cursor : match.start()], pending, statements)
        pending += match.group()
        cursor = match.end()
    pending = _split_unquoted_segment(script[cursor:], pending, statements).strip()
    if pending:
        statements.append(pending)
    return statements
