"""Add opt-in check-in state and persisted resident consent."""

from pathlib import Path

from alembic import op

revision = "009_checkin_consent"
down_revision = "008_ring_integration_completion"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the stage 2 check-in opt-in without removing the legacy flag."""
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """Remove the stage 2 check-in opt-in and resident consent records."""
    op.execute(
        Path(__file__).with_name("009_checkin_consent_downgrade.sql").read_text(encoding="utf-8")
    )
