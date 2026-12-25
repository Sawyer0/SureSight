"""Add waitlist signups table, rate-limit scopes, and waitlist email cap key."""

from pathlib import Path

from alembic import op

revision = "046_waitlist_signups"
down_revision = "045_ring_passwordless_ip_scope"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create app.waitlist_signups and widen rate-limit and email-cap constraints."""
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """Remove waitlist signup state and restore prior constraint sets."""
    op.execute(
        Path(__file__).with_name("046_waitlist_signups_downgrade.sql").read_text(encoding="utf-8")
    )
