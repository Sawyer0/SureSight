"""Create the canonical Stage 1 application schema."""

from __future__ import annotations

import re
from pathlib import Path

from alembic import op

revision = "001_stage1_core"
down_revision = None
branch_labels = None
depends_on = None

_TABLES_TO_DROP = (
    "deliveries",
    "usage_counters",
    "watches",
    "emergencies",
    "check_ins",
    "worker_jobs",
    "change_log",
    "pending_confirmations",
    "ring_webhook_events",
    "home_ref_counters",
    "devices",
    "members",
    "ring_links",
    "homes",
    "users",
)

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
    """Split PostgreSQL statements while preserving quoted and dollar-quoted text."""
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
    """Create all 15 app tables and supporting functions, triggers, and indexes."""
    migration_sql = Path(__file__).with_suffix(".sql").read_text(encoding="utf-8")
    for statement in _split_sql_statements(migration_sql):
        if statement.rstrip().endswith("CREATE SCHEMA IF NOT EXISTS app"):
            # The bootstrap role script creates app without granting database CREATE.
            continue
        op.execute(statement)


def downgrade() -> None:
    """Remove the Stage 1 application tables and supporting functions."""
    op.execute("DROP FUNCTION IF EXISTS app.purge_home_account(UUID, UUID)")
    for table_name in _TABLES_TO_DROP:
        op.execute(f"DROP TABLE IF EXISTS app.{table_name}")
    op.execute("DROP FUNCTION IF EXISTS app.prevent_change_log_mutation()")
