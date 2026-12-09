"""Persist the daily check-in enabled state independently of its schedule."""

from __future__ import annotations

from pathlib import Path

from alembic import op

revision = "003_checkin_enabled"
down_revision = "002_confirmation_targets"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the enabled flag with an enabled default for existing homes."""
    migration_sql = Path(__file__).with_suffix(".sql").read_text(encoding="utf-8")
    op.execute(migration_sql)


def downgrade() -> None:
    """Remove the daily check-in enabled flag."""
    migration_sql = (
        Path(__file__).with_name("003_checkin_enabled_downgrade.sql").read_text(encoding="utf-8")
    )
    op.execute(migration_sql)
