"""Add durable targets for approved V1 changes."""

from __future__ import annotations

import re
from pathlib import Path

from alembic import op

revision = "002_confirmation_targets"
down_revision = "001_stage1_core"
branch_labels = None
depends_on = None

_QUOTED_SQL_CONTENT = re.compile(
    r"--[^\r\n]*|/\*.*?\*/|'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|"
    r"(\$(?:[A-Za-z_][A-Za-z_0-9]*)?\$).*?\1",
    re.DOTALL,
)


def _split_unquoted_segment(
    segment: str,
    pending: str,
    statements: list[str],
) -> str:
    """Finish statements split by unquoted semicolons and return the remainder."""
    parts = segment.split(";")
    for part in parts[:-1]:
        statement = f"{pending}{part}".strip()
        if statement:
            statements.append(statement)
        pending = ""
    return f"{pending}{parts[-1]}"


def _split_sql_statements(script: str) -> list[str]:
    """Split SQL at unquoted semicolons, preserving PL/pgSQL function bodies."""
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


def upgrade() -> None:
    """Add typed settings, durable request records, and job kinds."""
    migration_sql = Path(__file__).with_suffix(".sql").read_text(encoding="utf-8")
    for statement in _split_sql_statements(migration_sql):
        op.execute(statement)


def downgrade() -> None:
    """Remove the V1 change targets added by this revision."""
    migration_sql = (
        Path(__file__)
        .with_name("002_confirmation_targets_downgrade.sql")
        .read_text(encoding="utf-8")
    )
    for statement in _split_sql_statements(migration_sql):
        op.execute(statement)
