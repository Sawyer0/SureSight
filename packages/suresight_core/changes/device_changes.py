"""Device changes for atomic confirmed change application."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from psycopg import Connection

from suresight_core.changes.target_rows import update_target_row


def update_device(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    device_id: UUID,
    enabled: bool,
    now: datetime,
) -> list[dict[str, object]]:
    return update_target_row(
        connection, "devices", home_id, device_id, {"checks_enabled": enabled}, now=now
    )
