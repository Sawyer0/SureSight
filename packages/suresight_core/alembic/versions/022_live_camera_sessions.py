"""Store one-use live-view tickets and Ring cleanup state."""

from pathlib import Path

from alembic import op

revision = "022_live_camera_sessions"
down_revision = "021_battery_watch_per_camera"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create durable live-view ticket and session state."""
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """Refuse to drop active Ring cleanup information."""
    op.execute(
        Path(__file__)
        .with_name("022_live_camera_sessions_downgrade.sql")
        .read_text(encoding="utf-8")
    )
