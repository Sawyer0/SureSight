"""Restore role-scoped access to the consent rows read by camera tools."""

from pathlib import Path

from alembic import op

revision = "020_camera_consent_read_access"
down_revision = "019_camera_check_delivery"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Grant camera tools read access and preserve consent write access."""
    op.execute(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    """Revoke only the table privileges added by this revision."""
    op.execute(
        Path(__file__)
        .with_name("020_camera_consent_read_access_downgrade.sql")
        .read_text(encoding="utf-8")
    )
