"""Separate household access levels from the person-at-home flag."""

from pathlib import Path

from alembic import op

revision = "029_household_role_model"
down_revision = "028_membership_preflight"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Convert legacy resident roles and enforce the target membership limits."""
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """Restore legacy roles if no flagged manager or holder would lose permissions."""
    op.execute(
        Path(__file__)
        .with_name("029_household_role_model_downgrade.sql")
        .read_text(encoding="utf-8")
    )
