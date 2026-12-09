"""Add idempotency state for inbound SMS confirmation replies."""

from pathlib import Path

from alembic import op

revision = "015_sms_inbound_events"
down_revision = "014_drop_legacy_checkin_flag"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the durable inbound SMS deduplication table."""
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """Remove inbound SMS deduplication state."""
    op.execute(
        Path(__file__).with_name("015_sms_inbound_events_downgrade.sql").read_text(encoding="utf-8")
    )
