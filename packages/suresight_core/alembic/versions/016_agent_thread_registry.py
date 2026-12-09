"""Register home-scoped LangGraph thread ownership."""

from pathlib import Path

from alembic import op

revision = "016_agent_thread_registry"
down_revision = "015_sms_inbound_events"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Backfill known threads and reject ambiguous historical ownership."""
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """Remove the home-to-thread registry."""
    op.execute(
        Path(__file__)
        .with_name("016_agent_thread_registry_downgrade.sql")
        .read_text(encoding="utf-8")
    )
