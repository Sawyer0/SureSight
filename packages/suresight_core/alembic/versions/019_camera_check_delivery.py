"""Allow privacy notifications for camera look-in checks."""

from pathlib import Path

from alembic import op

revision = "019_camera_check_delivery"
down_revision = "018_census_weather_locations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the distinct camera-check delivery kind."""
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """Restore the previous delivery-kind constraint without deleting records."""
    op.execute(
        Path(__file__)
        .with_name("019_camera_check_delivery_downgrade.sql")
        .read_text(encoding="utf-8")
    )
