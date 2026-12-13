"""Durable live-camera ticket and Ring-session persistence."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from psycopg import Connection

from suresight_core.authz.live_view_tokens import LiveViewClaims


@dataclass(frozen=True)
class LiveCameraTicket:
    """Verified camera and Ring-link identifiers for one consumed ticket."""

    ring_link_id: UUID
    ring_device_id: str
    power_source: str
    encryption_mode: str


@dataclass(frozen=True)
class DueLiveCameraSession:
    """Ring cleanup data returned for a session whose deadline has passed."""

    session_id: UUID
    ring_link_id: UUID
    ring_location_url: str


def consume_live_camera_ticket(
    connection: Connection[tuple[object, ...]],
    claims: LiveViewClaims,
    now: datetime,
) -> LiveCameraTicket | None:
    """Atomically consume a ticket and load its current Ring camera selection."""
    row = connection.execute(
        """UPDATE app.live_camera_sessions AS ticket
           SET status = 'starting', ticket_used_at = %s
           FROM app.devices AS device, app.ring_links AS ring_link
           WHERE ticket.ticket_id = %s AND ticket.user_id = %s
             AND ticket.member_id = %s AND ticket.home_id = %s
             AND ticket.device_id = %s AND ticket.role = %s
             AND ticket.is_person_at_home = %s
             AND ticket.status = 'issued' AND ticket.ticket_used_at IS NULL
             AND ticket.ticket_expires_at > %s
             AND device.id = ticket.device_id AND device.home_id = ticket.home_id
             AND device.is_camera IS TRUE
             AND ring_link.home_id = ticket.home_id AND ring_link.status = 'active'
           RETURNING ring_link.id, device.ring_device_id, device.power_source,
                     device.encryption_mode""",
        (
            now,
            claims.jti,
            claims.user_id,
            claims.member_id,
            claims.home_id,
            claims.camera_id,
            claims.role,
            claims.is_person_at_home,
            now,
        ),
    ).fetchone()
    if row is None:
        return None
    link_id, device_id, power_source, encryption_mode = row
    if (
        not isinstance(link_id, UUID)
        or not isinstance(device_id, str)
        or not isinstance(power_source, str)
        or not isinstance(encryption_mode, str)
    ):
        raise RuntimeError("Postgres returned invalid live-camera ticket data")
    return LiveCameraTicket(link_id, device_id, power_source, encryption_mode)


def record_live_camera_session(
    connection: Connection[tuple[object, ...]],
    ticket_id: str,
    session_id: UUID,
    ring_link_id: UUID,
    location_url: str,
    opened_at: datetime,
    close_at: datetime,
) -> bool:
    """Persist the exact Ring Location and the hard session deadline."""
    row = connection.execute(
        """UPDATE app.live_camera_sessions
           SET status = 'active', session_id = %s, ring_link_id = %s,
               ring_location_url = %s, opened_at = %s, close_at = %s,
               close_retry_at = %s
           WHERE ticket_id = %s AND status = 'starting' AND ticket_used_at IS NOT NULL
           RETURNING session_id""",
        (session_id, ring_link_id, location_url, opened_at, close_at, close_at, ticket_id),
    ).fetchone()
    return row is not None and row[0] == session_id


def fail_live_camera_ticket(connection: Connection[tuple[object, ...]], ticket_id: str) -> bool:
    """Mark a consumed ticket as failed after WHEP setup could not complete."""
    row = connection.execute(
        """UPDATE app.live_camera_sessions SET status = 'failed'
           WHERE ticket_id = %s AND status = 'starting' RETURNING ticket_id""",
        (ticket_id,),
    ).fetchone()
    return row is not None


def active_live_camera_session(
    connection: Connection[tuple[object, ...]], session_id: UUID, user_id: UUID
) -> DueLiveCameraSession | None:
    """Load one active session only when the authenticated user owns it."""
    row = connection.execute(
        """SELECT session.session_id, session.ring_link_id, session.ring_location_url
           FROM app.live_camera_sessions AS session
           WHERE session.session_id = %s AND session.user_id = %s
             AND session.status = 'active'""",
        (session_id, user_id),
    ).fetchone()
    return _session_record(row)


def live_camera_session_state(
    connection: Connection[tuple[object, ...]], session_id: UUID, user_id: UUID
) -> tuple[str, DueLiveCameraSession | None] | None:
    """Read an owned session state so explicit stop can be idempotent."""
    row = connection.execute(
        """SELECT status, session_id, ring_link_id, ring_location_url
           FROM app.live_camera_sessions
           WHERE session_id = %s AND user_id = %s""",
        (session_id, user_id),
    ).fetchone()
    if row is None:
        return None
    status, stored_id, link_id, location = row
    if status == "closed":
        return "closed", None
    if status != "active":
        return str(status), None
    return "active", _session_record((stored_id, link_id, location))


def due_live_camera_sessions(
    connection: Connection[tuple[object, ...]], now: datetime, limit: int = 100
) -> tuple[DueLiveCameraSession, ...]:
    """List active Ring sessions whose power-specific close deadline has passed."""
    rows = connection.execute(
        """SELECT session_id, ring_link_id, ring_location_url
           FROM app.live_camera_sessions
           WHERE status = 'active' AND close_retry_at <= %s
           ORDER BY close_at, session_id LIMIT %s""",
        (now, limit),
    ).fetchall()
    return tuple(record for row in rows if (record := _session_record(row)) is not None)


def record_live_camera_close_failure(
    connection: Connection[tuple[object, ...]], session_id: UUID, now: datetime
) -> bool:
    """Back off transient Ring DELETE failures and stop after five attempts."""
    row = connection.execute(
        """UPDATE app.live_camera_sessions
           SET close_attempts = close_attempts + 1,
               close_retry_at = CASE
                   WHEN close_at <= %s THEN %s + make_interval(
                       secs => LEAST(POWER(2, close_attempts)::INT, 16))
                   ELSE LEAST(
                       close_at,
                       %s + make_interval(secs => LEAST(POWER(2, close_attempts)::INT, 16))
                   )
               END,
               status = CASE WHEN close_attempts + 1 >= 5 THEN 'failed' ELSE status END,
               session_id = CASE WHEN close_attempts + 1 >= 5 THEN NULL ELSE session_id END,
               ring_location_url = CASE
                   WHEN close_attempts + 1 >= 5 THEN NULL ELSE ring_location_url
               END
           WHERE session_id = %s AND status = 'active'
           RETURNING session_id""",
        (now, now, now, session_id),
    ).fetchone()
    return row is not None


def mark_live_camera_session_closed(
    connection: Connection[tuple[object, ...]], session_id: UUID, now: datetime
) -> bool:
    """Mark a Ring session closed and remove its private Location URL."""
    row = connection.execute(
        """UPDATE app.live_camera_sessions
           SET status = 'closed', closed_at = %s, ring_location_url = NULL
           WHERE session_id = %s AND status = 'active'
           RETURNING session_id""",
        (now, session_id),
    ).fetchone()
    return row is not None


def _session_record(row: tuple[object, ...] | None) -> DueLiveCameraSession | None:
    """Validate persisted Ring cleanup fields before they reach HTTP transport."""
    if row is None:
        return None
    session_id, ring_link_id, location_url = row
    if not isinstance(session_id, UUID) or not isinstance(ring_link_id, UUID):
        raise RuntimeError("Postgres returned invalid live-camera session identifiers")
    if not isinstance(location_url, str) or not location_url:
        raise RuntimeError("Postgres returned an invalid Ring session Location")
    return DueLiveCameraSession(session_id, ring_link_id, location_url)
