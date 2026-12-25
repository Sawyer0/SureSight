"""Separate Ring onboarding IP rate limits from email sign-in."""

from pathlib import Path

from alembic import op

revision = "045_ring_passwordless_ip_scope"
down_revision = "044_ring_passwordless_limits"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Allow a distinct keyed Ring source-IP rate-limit scope."""
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """Remove Ring source-IP counters and restore the prior scope set."""
    op.execute(
        Path(__file__)
        .with_name("045_ring_passwordless_ip_scope_downgrade.sql")
        .read_text(encoding="utf-8")
    )
