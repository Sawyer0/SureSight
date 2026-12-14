"""Remove check-in, emergency escalation, and SMS authentication schema."""

from pathlib import Path

from alembic import op

revision = "042_remove_checkin_sms_emergency"
down_revision = "041_condition_alert_outbox"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Purge retired data and remove schema used only by cut V1 features."""
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """Restore empty legacy structures; purged feature data cannot be recovered."""
    op.execute(
        Path(__file__)
        .with_name("042_remove_checkin_sms_emergency_downgrade.sql")
        .read_text(encoding="utf-8")
    )
