"""Add an indexed, durable projection of Ring event facts."""

from pathlib import Path

from alembic import op

revision = "031_ring_home_activity_event"
down_revision = "030_membership_audit_context"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the Ring event activity projection without changing inbox rows."""
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """Remove only the additive event projection and its indexes."""
    op.execute(
        Path(__file__)
        .with_name("031_ring_home_activity_event_downgrade.sql")
        .read_text(encoding="utf-8")
    )
