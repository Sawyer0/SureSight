"""Remove the superseded singular check-in opt-in flag."""

from pathlib import Path

from alembic import op

revision = "014_drop_legacy_checkin_flag"
down_revision = "013_web_auth_state"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Drop the legacy flag after all runtime consumers use checkins_enabled."""
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """Restore the historical column for migration rollback compatibility."""
    op.execute(
        Path(__file__)
        .with_name("014_drop_legacy_checkin_flag_downgrade.sql")
        .read_text(encoding="utf-8")
    )
