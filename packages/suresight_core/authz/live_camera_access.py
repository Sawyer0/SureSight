"""Current membership and consent checks for browser live-camera sessions."""

from __future__ import annotations

from uuid import UUID

from psycopg import Connection

from suresight_core.billing.subscriptions import entitlement_allows_paid_features


def live_camera_access_error(
    connection: Connection[tuple[object, ...]],
    user_id: UUID,
    member_id: UUID,
    home_id: UUID,
    role: str,
    is_person_at_home: bool,
    *,
    app_env: str,
    staging_override: bool,
) -> str | None:
    """Recheck subscription, access level, resident flag, look-in grant, and consent."""
    row = connection.execute(
        """SELECT member.role, member.can_look_in, member.is_person_at_home,
                  home.subscription_status,
                  (home.look_in_paused IS FALSE),
                  EXISTS (
                      SELECT 1 FROM app.home_consents AS consent
                      JOIN app.members AS resident ON resident.id = consent.member_id
                      WHERE consent.home_id = home.id AND consent.purpose = 'look_in'
                        AND consent.revoked_at IS NULL AND resident.is_person_at_home IS TRUE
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
    (
        current_role,
        current_can_look_in,
        current_is_person_at_home,
        subscription_status,
        unpaused,
        consented,
    ) = row
    if (
        current_role != role
        or not isinstance(current_can_look_in, bool)
        or type(current_is_person_at_home) is not bool
        or current_is_person_at_home != is_person_at_home
    ):
        return "LIVE_VIEW_UNAUTHORIZED"
    if not isinstance(subscription_status, str):
        raise RuntimeError("Postgres returned an invalid live-camera subscription state")
    if not entitlement_allows_paid_features(
        subscription_status, app_env=app_env, staging_override=staging_override
    ):
        return "SUBSCRIPTION_INACTIVE"
    if (
        role != "holder"
        and not is_person_at_home
        and not (role in {"manager", "circle_member"} and current_can_look_in)
    ):
        return "NOT_ALLOWED"
    if unpaused is not True:
        return "LOOK_IN_PAUSED"
    if consented is not True:
        return "CONSENT_REQUIRED"
    return None
