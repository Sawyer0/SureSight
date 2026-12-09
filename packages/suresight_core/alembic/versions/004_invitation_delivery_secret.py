"""Persist invitation delivery secrets as versioned ciphertext."""

from __future__ import annotations

from pathlib import Path

from alembic import op

revision = "004_invitation_delivery_secret"
down_revision = "003_checkin_enabled"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add nullable encrypted token storage for pending invitation delivery."""
    migration_sql = Path(__file__).with_suffix(".sql").read_text(encoding="utf-8")
    op.execute(migration_sql)


def downgrade() -> None:
    """Remove invitation delivery ciphertext storage."""
    migration_sql = (
        Path(__file__)
        .with_name("004_invitation_delivery_secret_downgrade.sql")
        .read_text(encoding="utf-8")
    )
    op.execute(migration_sql)
