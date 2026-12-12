"""Persist access-level and resident context on approvals and change audit rows."""

from pathlib import Path

from alembic import op

revision = "030_membership_audit_context"
down_revision = "029_household_role_model"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Backfill resident context and keep immutable change history attributable."""
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """Restore legacy role snapshots when the resident flag is representable."""
    op.execute(
        Path(__file__)
        .with_name("030_membership_audit_context_downgrade.sql")
        .read_text(encoding="utf-8")
    )
