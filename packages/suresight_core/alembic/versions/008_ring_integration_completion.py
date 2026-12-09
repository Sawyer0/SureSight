"""Allow durable retries for Ring Appstore integration completion."""

from pathlib import Path

from alembic import op

revision = "008_ring_integration_completion"
down_revision = "007_ring_media_sessions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the Ring integration completion job kind."""
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """Remove the Ring integration completion job kind."""
    op.execute(
        Path(__file__)
        .with_name("008_ring_integration_completion_downgrade.sql")
        .read_text(encoding="utf-8")
    )
