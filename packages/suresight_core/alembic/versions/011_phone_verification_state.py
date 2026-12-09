"""Persist verified phone state and challenge throttling."""

from pathlib import Path

from alembic import op

revision = "011_phone_verification_state"
down_revision = "010_delivery_provider_state"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add durable phone verification and challenge state."""
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """Remove phone verification state."""
    op.execute(
        Path(__file__)
        .with_name("011_phone_verification_state_downgrade.sql")
        .read_text(encoding="utf-8")
    )
