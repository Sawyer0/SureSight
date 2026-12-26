"""Track Ring nonce verification before camera discovery."""

from pathlib import Path

from alembic import op

revision = "047_ring_posted_before_discovery"
down_revision = "046_waitlist_signups"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Persist whether a staged nonce has activated Ring device access."""
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """Remove staged Ring integration progress."""
    op.execute(
        Path(__file__)
        .with_name("047_ring_posted_before_discovery_downgrade.sql")
        .read_text(encoding="utf-8")
    )
