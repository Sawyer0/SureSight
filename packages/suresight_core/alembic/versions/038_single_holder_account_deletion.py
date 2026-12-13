"""Allow the verified holder to delete their home after explicit confirmation."""

from pathlib import Path

from alembic import op

revision = "038_account_deletion"
down_revision = "037_delivered_camera_snapshots"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Require the home holder identity instead of a second-person approval row."""
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """Restore the approved-confirmation purge contract."""
    op.execute(
        Path(__file__)
        .with_name("038_single_holder_account_deletion_downgrade.sql")
        .read_text(encoding="utf-8")
    )
