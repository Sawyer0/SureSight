"""Store solar history and scheduled package camera state."""

from pathlib import Path

from alembic import op

revision = "027_package_watch_and_solar"
down_revision = "026_alexa_smart_home_sensors"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add solar history and timestamped package-watch camera state."""
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """Remove solar history, package-watch timestamps, fields, and job kinds."""
    op.execute(
        Path(__file__)
        .with_name("027_package_watch_and_solar_downgrade.sql")
        .read_text(encoding="utf-8")
    )
