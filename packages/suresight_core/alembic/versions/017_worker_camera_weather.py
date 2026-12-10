"""Add durable weather grid caching and watch start notification state."""

from pathlib import Path

from alembic import op

revision = "017_worker_camera_weather"
down_revision = "016_agent_thread_registry"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add nullable geocoding/cache fields and watch notification state."""
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """Remove weather cache fields and watch start notification state."""
    op.execute(
        Path(__file__)
        .with_name("017_worker_camera_weather_downgrade.sql")
        .read_text(encoding="utf-8")
    )
