"""Persist condition alert incidents and dispatch events."""

from pathlib import Path

from alembic import op

revision = "041_condition_alert_outbox"
down_revision = "040_ring_camera_classification"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add an incident ledger and durable delivery outbox for V1 conditions."""
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """Remove condition alert state after protecting sent history."""
    op.execute(
        Path(__file__)
        .with_name("041_condition_alert_outbox_downgrade.sql")
        .read_text(encoding="utf-8")
    )
