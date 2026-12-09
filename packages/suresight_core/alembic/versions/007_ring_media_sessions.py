"""Track Ring-backed media work for immediate account unlink teardown."""

from pathlib import Path

from alembic import op

revision = "007_ring_media_sessions"
down_revision = "006_unclaimed_ring_tokens"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add a durable session registry tied to one home, link, and device."""
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """Remove the session registry and its composite key constraints."""
    op.execute(
        Path(__file__)
        .with_name("007_ring_media_sessions_downgrade.sql")
        .read_text(encoding="utf-8")
    )
