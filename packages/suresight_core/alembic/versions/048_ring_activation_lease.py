"""Fence staged Ring activation without holding database locks over HTTP."""

from pathlib import Path

from alembic import op

revision = "048_ring_activation_lease"
down_revision = "047_ring_posted_before_discovery"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add an expiring lease for Ring nonce activation requests."""
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """Remove the staged Ring activation lease fields."""
    op.execute(
        Path(__file__)
        .with_name("048_ring_activation_lease_downgrade.sql")
        .read_text(encoding="utf-8")
    )
