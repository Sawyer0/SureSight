"""Verified identity, home consent, and camera-rate gates for MCP tools."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import cast
from uuid import UUID

from fastmcp import Context
from fastmcp.tools.base import ToolResult
from psycopg import Connection
from psycopg_pool import ConnectionPool
from services.mcp.camera_tool_runtime import connection_pool, read_write_pools
from services.mcp.database import ToolDatabasePools

from suresight_core.authz.session_tokens import SessionClaims
from suresight_core.billing.subscriptions import entitlement_allows_paid_features
from suresight_core.channels.delivery_metrics import DeliveryMetrics
from suresight_core.channels.delivery_router import deliver_notification
from suresight_core.channels.delivery_types import Channel, Notification, NotificationProvider
from suresight_core.db.rate_limit_metrics import record_postgres_rate_limit_decision
from suresight_core.jobs.ids import require_ulid


@dataclass(frozen=True)
class CameraToolState:
    """Verified identity with role-routed database pools."""

    claims: SessionClaims
    read_pool: ConnectionPool
    pools: ToolDatabasePools


async def camera_tool_state(context: Context) -> CameraToolState | ToolResult:
    """Load verified claims and both database roles from middleware state."""
    claims_value = await context.get_state("suresight_session_claims")
    read_value = await context.get_state("suresight_database_pool")
    pools_value = await context.get_state("suresight_database_pools")
    pools = read_write_pools(pools_value)
    read_pool = connection_pool(read_value)
    if not isinstance(claims_value, SessionClaims) or read_pool is None or pools is None:
        return ToolResult(
            content="UNAUTHORIZED: verified camera session is unavailable", is_error=True
        )
    if claims_value.home_id is None or claims_value.member_id is None:
        return ToolResult(content="NOT_ALLOWED: camera tools require a home member", is_error=True)
    return CameraToolState(claims_value, read_pool, pools)


def camera_access_error(
    connection: Connection[tuple[object, ...]],
    claims: SessionClaims,
    *,
    app_env: str = "production",
    staging_override: bool = False,
) -> str | None:
    """Require the verified holder before checking consent or camera state."""
    if claims.role != "holder":
        return "NOT_ALLOWED: only the account holder can use camera tools"
    row = connection.execute(
        """SELECT home.look_in_paused, home.subscription_status,
                  EXISTS (
                      SELECT 1 FROM app.home_consents AS consent
                      JOIN app.members AS resident ON resident.id = consent.member_id
                      WHERE consent.home_id = home.id AND consent.purpose = 'look_in'
                        AND consent.revoked_at IS NULL AND resident.is_person_at_home IS TRUE
                        AND resident.invite_status = 'accepted'
                  )
           FROM app.homes AS home WHERE home.id = %s""",
        (claims.home_id,),
    ).fetchone()
    if row is None:
        return "HOME_REQUIRED: the verified home was not found"
    if row[0] is True:
        return "LOOK_IN_PAUSED: the person at home paused camera access"
    if not isinstance(row[1], str):
        raise RuntimeError("Postgres returned an invalid home subscription status")
    if not entitlement_allows_paid_features(
        row[1], app_env=app_env, staging_override=staging_override
    ):
        return "SUBSCRIPTION_INACTIVE: paid camera features require an active subscription"
    if row[2] is not True:
        return "CONSENT_REQUIRED: the person at home must enable look-in"
    return None


def media_get_access_error(claims: SessionClaims) -> str | None:
    """Require the verified account-holder role for recorded camera media."""
    if claims.role != "holder":
        return "NOT_ALLOWED: only the account holder can request recorded camera media"
    return None


def media_delivery_access_error(
    pool: ConnectionPool[Connection[tuple[object, ...]]],
    claims: SessionClaims,
    *,
    kind: str,
) -> str | None:
    """Revalidate holder membership, active look-in consent, and media sharing."""
    if claims.role != "holder":
        return "NOT_ALLOWED: only the account holder can request recorded camera media"
    if claims.home_id is None or claims.member_id is None or claims.user_id is None:
        return "NOT_ALLOWED: media access requires a verified home member"
    with pool.connection() as connection:
        row = connection.execute(
            """SELECT member.role, member.is_person_at_home, home.look_in_paused,
                      home.media_photos_enabled, home.media_clips_enabled,
                      EXISTS (
                          SELECT 1 FROM app.home_consents AS consent
                          JOIN app.members AS resident ON resident.id = consent.member_id
                          WHERE consent.home_id = home.id AND consent.purpose = 'look_in'
                            AND consent.revoked_at IS NULL
                            AND resident.is_person_at_home IS TRUE
                            AND resident.invite_status = 'accepted'
                      )
               FROM app.members AS member
               JOIN app.homes AS home ON home.id = member.home_id
               WHERE member.id = %s AND member.user_id = %s AND member.home_id = %s
                 AND member.invite_status = 'accepted'""",
            (claims.member_id, claims.user_id, claims.home_id),
        ).fetchone()
    if row is None:
        return "NOT_ALLOWED: current home membership is unavailable"
    role, is_person_at_home, look_in_paused, photos_enabled, clips_enabled, consented = row
    if (
        not isinstance(role, str)
        or type(is_person_at_home) is not bool
        or type(look_in_paused) is not bool
        or type(photos_enabled) is not bool
        or type(clips_enabled) is not bool
        or type(consented) is not bool
    ):
        raise RuntimeError("Postgres returned invalid current media authorization state")
    if role != "holder":
        return "NOT_ALLOWED: current membership is not the account holder"
    if not is_person_at_home or look_in_paused or not consented:
        return "NOT_ALLOWED: current look-in consent is unavailable"
    sharing_enabled = photos_enabled if kind == "snapshot" else clips_enabled
    if not sharing_enabled:
        return "MEDIA_NOT_ALLOWED: ask the person at home to enable media sharing"
    return None


def consume_camera_check(
    connection: Connection[tuple[object, ...]], claims: SessionClaims, now: datetime
) -> bool:
    """Atomically enforce three camera-check calls per UTC hour and member."""
    if claims.home_id is None or claims.member_id is None:
        return False
    window_start = now.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    row = connection.execute(
        """INSERT INTO app.usage_counters (home_id, member_id, kind, window_start, count)
           VALUES (%s, %s, 'camera_check', %s, 1)
           ON CONFLICT (home_id, member_id, kind, window_start)
           DO UPDATE SET count = app.usage_counters.count + 1
           WHERE app.usage_counters.count < 3
           RETURNING count""",
        (claims.home_id, claims.member_id, window_start),
    ).fetchone()
    if row is None:
        record_postgres_rate_limit_decision("camera_check", "rejected")
        return False
    if not isinstance(row[0], int):
        raise RuntimeError("Postgres returned a non-integer camera-check usage count")
    record_postgres_rate_limit_decision("camera_check", "allowed" if row[0] <= 3 else "rejected")
    return row[0] <= 3


def notify_person_at_home(
    connection: Connection[tuple[object, ...]],
    claims: SessionClaims,
    request_id: str,
    providers: Mapping[Channel, NotificationProvider],
    metrics: DeliveryMetrics,
    now: datetime,
    *,
    app_env: str = "production",
    staging_override: bool = False,
) -> str:
    """Deliver a generic camera-use notice without naming the requesting member."""
    if claims.is_person_at_home:
        return "not_required"
    require_ulid(request_id)
    recipients = connection.execute(
        """SELECT resident.id FROM app.members AS resident
           JOIN app.home_consents AS consent ON consent.member_id = resident.id
           WHERE resident.home_id = %s AND resident.is_person_at_home IS TRUE
             AND resident.invite_status = 'accepted' AND consent.purpose = 'look_in'
             AND consent.revoked_at IS NULL ORDER BY resident.id""",
        (claims.home_id,),
    ).fetchall()
    if not recipients:
        return "consent_missing"
    if len(recipients) != 1 or not isinstance(recipients[0][0], UUID):
        raise RuntimeError("Postgres returned an invalid look-in consent recipient")
    result = deliver_notification(
        connection,
        Notification(
            home_id=cast(UUID, claims.home_id),
            member_id=recipients[0][0],
            kind="camera_check",
            request_id=request_id,
            body="Someone in your home circle used camera look-in.",
        ),
        providers,
        metrics,
        now,
        text_enabled="text" in providers,
        app_env=app_env,
        staging_override=staging_override,
    )
    return result.status
