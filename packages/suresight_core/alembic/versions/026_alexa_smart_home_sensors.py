"""Persist Alexa Smart Home links and virtual sensor state."""

from pathlib import Path

from alembic import op

revision = "026_alexa_smart_home_sensors"
down_revision = "025_slo_evaluations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add encrypted Smart Home links, sensors, and worker job support."""
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """Remove Alexa Smart Home storage and restore the worker job constraint."""
    op.execute(
        Path(__file__)
        .with_name("026_alexa_smart_home_sensors_downgrade.sql")
        .read_text(encoding="utf-8")
    )
