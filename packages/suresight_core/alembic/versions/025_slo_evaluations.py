"""Persist daily check-in and emergency SLO evaluations."""

from pathlib import Path

from alembic import op

revision = "025_slo_evaluations"
down_revision = "024_worker_job_traceparent"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the daily evaluation ledger and durable worker job kind."""
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """Remove daily evaluations and restore the worker job kind constraint."""
    op.execute(
        Path(__file__).with_name("025_slo_evaluations_downgrade.sql").read_text(encoding="utf-8")
    )
