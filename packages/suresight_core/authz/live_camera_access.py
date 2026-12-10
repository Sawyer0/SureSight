"""Current membership and consent checks for browser live-camera sessions."""

from __future__ import annotations

from uuid import UUID

from psycopg import Connection


def live_camera_access_error(
    connection: Connection[tuple[object, ...]],
    user_id: UUID,
    member_id: UUID,
    home_id: UUID,
    role: str,
) -> str | None:
    """Recheck current membership, role, look-in permission, consent, and pause state."""
    row = connection.execute(
        """SELECT member.role, member.can_look_in,
                  (home.look_in_paused IS FALSE),
                  EXISTS (
                      SELECT 1 FROM app.home_consents AS consent
                      JOIN app.members AS resident ON resident.id = consent.member_id
                      WHERE consent.home_id = home.id AND consent.purpose = 'look_in'
                        AND consent.revoked_at IS NULL AND resident.role = 'person_at_home'
                        AND resident.invite_status = 'accepted'
                  )
           FROM app.members AS member
           JOIN app.homes AS home ON home.id = member.home_id
           WHERE member.id = %s AND member.user_id = %s AND member.home_id = %s
             AND member.invite_status = 'accepted'""",
        (member_id, user_id, home_id),
    ).fetchone()
    if row is None:
        return "LIVE_VIEW_UNAUTHORIZED"
    current_role, current_can_look_in, unpaused, consented = row
    if current_role != role or not isinstance(current_can_look_in, bool):
        return "LIVE_VIEW_UNAUTHORIZED"
    if role not in {"holder", "person_at_home"} and not (
        role in {"manager", "circle_member"} and current_can_look_in
    ):
        return "NOT_ALLOWED"
    if unpaused is not True:
        return "LOOK_IN_PAUSED"
    if consented is not True:
        return "CONSENT_REQUIRED"
    return None
