"""Reject household membership conflicts before the access-level migration."""

from pathlib import Path

from alembic import op

revision = "028_membership_preflight"
down_revision = "027_package_watch_and_solar"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Fail with affected household and user identifiers before any row consolidation."""
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """The preflight has no persistent schema changes to reverse."""
