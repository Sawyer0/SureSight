"""Store the account holder's Change Assistant review preference."""

from pathlib import Path

from alembic import op

revision = "043_change_review_preference"
down_revision = "042_remove_checkin_sms_emergency"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Enable proposal review by default for existing and new users."""
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """Remove the preference column."""
    op.execute(
        Path(__file__)
        .with_name("043_change_review_preference_downgrade.sql")
        .read_text(encoding="utf-8")
    )
