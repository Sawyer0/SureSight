"""Persist independently approved opt-in camera event checks."""

from pathlib import Path

from alembic import op

revision = "035_camera_event_checks"
down_revision = "034_camera_observation_health"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add event check settings with notification recipient references."""
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """Remove event check settings and their notification reference guard."""
    op.execute(
        Path(__file__).with_name("035_camera_event_checks_downgrade.sql").read_text(
            encoding="utf-8"
        )
    )
