"""Add a separate rate-limit scope for Ring passwordless sessions."""

from pathlib import Path

from alembic import op

revision = "044_ring_passwordless_limits"
down_revision = "043_change_review_preference"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Allow keyed Ring nonce counters in the shared auth rate-limit table."""
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """Remove temporary Ring nonce counters and restore the prior scope set."""
    op.execute(
        Path(__file__)
        .with_name("044_ring_passwordless_rate_limits_downgrade.sql")
        .read_text(encoding="utf-8")
    )
