"""Add durable targets for approved V1 changes."""

from __future__ import annotations

from pathlib import Path

from alembic import op

from suresight_core.db.sql_scripts import split_sql_statements

revision = "002_confirmation_targets"
down_revision = "001_stage1_core"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add typed settings, durable request records, and job kinds."""
    migration_sql = Path(__file__).with_suffix(".sql").read_text(encoding="utf-8")
    for statement in split_sql_statements(migration_sql):
        op.execute(statement)


def downgrade() -> None:
    """Remove the V1 change targets added by this revision."""
    migration_sql = (
        Path(__file__)
        .with_name("002_confirmation_targets_downgrade.sql")
        .read_text(encoding="utf-8")
    )
    for statement in split_sql_statements(migration_sql):
        op.execute(statement)
