"""Track bounded package follow-up pairs for each active incident."""

from pathlib import Path

from alembic import op

revision = "039_package_followup_caps"
down_revision = "038_account_deletion"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Persist an incident identity and the number of reserved look pairs."""
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """Remove package follow-up cap state."""
    op.execute(
        Path(__file__)
        .with_name("039_package_followup_caps_downgrade.sql")
        .read_text(encoding="utf-8")
    )
