"""Persist distributed trace context on durable worker jobs."""

from pathlib import Path

from alembic import op

revision = "024_worker_job_traceparent"
down_revision = "023_live_camera_close_retries"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add nullable W3C trace context to worker jobs."""
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """Remove persisted trace context from worker jobs."""
    op.execute(
        Path(__file__)
        .with_name("024_worker_job_traceparent_downgrade.sql")
        .read_text(encoding="utf-8")
    )
