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
    *,
    app_env: str,
    staging_override: bool,
) -> str | None:
    """Recheck holder membership, subscription, camera consent, and pause state."""
    if role != "holder":
        return "LIVE_VIEW_UNAUTHORIZED"
    row = connection.execute(
        """SELECT member.role, home.subscription_status,
                  (home.look_in_paused IS FALSE),
                  EXISTS (
                      SELECT 1 FROM app.home_consents AS consent
                      JOIN app.members AS resident ON resident.id = consent.member_id
                      WHERE consent.home_id = home.id AND consent.purpose = 'look_in'
                        AND consent.revoked_at IS NULL AND resident.role = 'holder'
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
    current_role, subscription_status, unpaused, consented = row
    if current_role != "holder" or current_role != role:
        return "LIVE_VIEW_UNAUTHORIZED"
    if not isinstance(subscription_status, str):
        raise RuntimeError("Postgres returned an invalid live-camera subscription state")
    if not entitlement_allows_paid_features(
        subscription_status, app_env=app_env, staging_override=staging_override
    ):
        return "SUBSCRIPTION_INACTIVE"
    if unpaused is not True:
        return "LOOK_IN_PAUSED"
    if consented is not True:
        return "CONSENT_REQUIRED"
    return None
