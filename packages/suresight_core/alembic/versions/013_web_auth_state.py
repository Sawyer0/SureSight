"""Add passwordless web authentication and durable sessions."""

from pathlib import Path

from alembic import op

revision = "013_web_auth_state"
down_revision = "012_worker_job_requeue_audit"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create durable state for one-time email codes and revocable sessions."""
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """Remove web authentication state."""
    op.execute(
        Path(__file__).with_name("013_web_auth_state_downgrade.sql").read_text(encoding="utf-8")
    )
