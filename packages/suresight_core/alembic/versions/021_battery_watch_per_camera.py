"""Track battery camera looks independently for each camera and home day."""

from pathlib import Path

from alembic import op

revision = "021_battery_watch_per_camera"
down_revision = "020_camera_consent_read_access"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create durable per-camera daily counters for automated looks."""
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """Drop per-camera daily automated-look counters."""
    op.execute(
        Path(__file__)
        .with_name("021_battery_watch_per_camera_downgrade.sql")
        .read_text(encoding="utf-8")
    )
