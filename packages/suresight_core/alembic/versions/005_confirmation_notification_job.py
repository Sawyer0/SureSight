"""Add the durable multi-party confirmation notification job kind."""

from __future__ import annotations

from pathlib import Path

from alembic import op

revision = "005_confirmation_notice"
down_revision = "004_invitation_delivery_secret"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Allow durable notification jobs for additional media-sharing approvers."""
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """Remove the multi-party confirmation notification job kind."""
    migration_sql = (
        Path(__file__)
        .with_name("005_confirmation_notification_job_downgrade.sql")
        .read_text(encoding="utf-8")
    )
    op.execute(migration_sql)
