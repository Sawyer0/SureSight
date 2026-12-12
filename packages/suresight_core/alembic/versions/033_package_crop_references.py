"""Keep compact package-area references for event-triggered comparisons."""

from pathlib import Path

from alembic import op

revision = "033_package_crop_references"
down_revision = "032_alexa_sensor_transitions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add fixed-size grayscale references without retaining camera frames."""
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """Remove compact package comparison references."""
    op.execute(
        Path(__file__)
        .with_name("033_package_crop_references_downgrade.sql")
        .read_text(encoding="utf-8")
    )
