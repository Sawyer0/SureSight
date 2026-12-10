"""Persist bounded retry timing for Ring live-session cleanup."""

from pathlib import Path

from alembic import op

revision = "023_live_camera_close_retries"
down_revision = "022_live_camera_sessions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add durable close retry state for transient Ring failures."""
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """Drop durable close retry state."""
    op.execute(
        Path(__file__)
        .with_name("023_live_camera_close_retries_downgrade.sql")
        .read_text(encoding="utf-8")
    )
