"""Record operator job replays."""

from pathlib import Path

from alembic import op

revision = "012_worker_job_requeue_audit"
down_revision = "011_phone_verification_state"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create durable replay audit rows."""
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """Restore the legacy switch and remove replay audit rows."""
    op.execute(
        Path(__file__).with_name("012_worker_job_requeue_audit_downgrade.sql").read_text(
            encoding="utf-8"
        )
    )
