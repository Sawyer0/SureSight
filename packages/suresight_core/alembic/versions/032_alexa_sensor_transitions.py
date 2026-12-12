"""Retain timestamped Alexa virtual-sensor state transitions."""

from pathlib import Path

from alembic import op

revision = "032_alexa_sensor_transitions"
down_revision = "031_ring_home_activity_event"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create an append-only transition history for changed sensor states."""
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """Remove sensor transition history."""
    op.execute(
        Path(__file__)
        .with_name("032_alexa_sensor_transitions_downgrade.sql")
        .read_text(encoding="utf-8")
    )
