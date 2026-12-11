"""Shared selection of an independent camera-settings approver."""

from __future__ import annotations

from uuid import UUID

from psycopg import Connection


def active_camera_settings_approver_ids(
    connection: Connection[tuple[object, ...]], home_id: UUID, requester_member_id: UUID
) -> tuple[UUID, ...]:
    """Choose one accepted holder or manager other than the requester."""
    rows = connection.execute(
        """SELECT id, role FROM app.members
           WHERE home_id = %s AND invite_status = 'accepted'
             AND role IN ('holder', 'manager') AND id <> %s
           ORDER BY CASE role WHEN 'holder' THEN 0 ELSE 1 END, id
           LIMIT 1 FOR SHARE""",
        (home_id, requester_member_id),
    ).fetchall()
    if not rows:
        return ()
    if (
        len(rows) != 1
        or not isinstance(rows[0][0], UUID)
        or rows[0][1] not in {"holder", "manager"}
    ):
        raise RuntimeError("Postgres returned invalid camera settings approver data")
    return (rows[0][0],)
