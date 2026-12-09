"""Persist push subscriptions, email suppression, events, and daily caps."""

from pathlib import Path

from alembic import op


revision = "010_delivery_provider_state"
down_revision = "009_checkin_consent"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create durable state for configured delivery providers."""
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """Remove provider state added by this revision."""
    op.execute(
        Path(__file__).with_name("010_delivery_provider_state_downgrade.sql").read_text(
            encoding="utf-8"
        )
    )
