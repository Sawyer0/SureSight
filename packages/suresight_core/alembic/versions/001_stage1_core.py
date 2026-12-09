"""Create the canonical Stage 1 application schema."""

from __future__ import annotations

from pathlib import Path

from alembic import op

from suresight_core.db.sql_scripts import split_sql_statements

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


def upgrade() -> None:
    """Create all 15 app tables and supporting functions, triggers, and indexes."""
    migration_sql = Path(__file__).with_suffix(".sql").read_text(encoding="utf-8")
    for statement in split_sql_statements(migration_sql):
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
