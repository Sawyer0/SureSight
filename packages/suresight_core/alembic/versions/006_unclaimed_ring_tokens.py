"""Stage encrypted Ring OAuth tokens until the user claims their account."""

from __future__ import annotations

from pathlib import Path

from alembic import op

revision = "006_unclaimed_ring_tokens"
down_revision = "005_confirmation_notice"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the short-lived, account-hash-indexed Ring token pool."""
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """Remove unclaimed Ring tokens without changing active Ring links."""
    op.execute(
        Path(__file__)
        .with_name("006_unclaimed_ring_tokens_downgrade.sql")
        .read_text(encoding="utf-8")
    )
