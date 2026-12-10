"""Durable ownership records for LangGraph checkpoint threads."""

from __future__ import annotations

from datetime import UTC, datetime

from psycopg import Connection

from suresight_core.authz.membership import verify_membership
from suresight_core.authz.session_tokens import (
    SessionClaims,
    SessionIdentityError,
)


def register_verified_session_thread(
    connection: Connection[tuple[object, ...]],
    claims: SessionClaims,
    now: datetime | None = None,
) -> None:
    """Register a verified thread before tool dispatch; reject ownership collisions."""
    if claims.home_id is None or claims.thread_id is None:
        raise SessionIdentityError("MCP tool sessions require a home and checkpoint thread")
    timestamp = now if now is not None else datetime.now(UTC)
    if timestamp.tzinfo is None or timestamp.utcoffset() != UTC.utcoffset(timestamp):
        raise ValueError("Thread registry timestamps must be UTC")
    if claims.role == "system_agent":
        home = connection.execute(
            "SELECT id FROM app.homes WHERE id = %s FOR SHARE",
            (claims.home_id,),
        ).fetchone()
        if home is None:
            raise SessionIdentityError("System-agent thread home is unavailable")
    else:
        verify_membership(connection, claims)
    row = connection.execute(
        """INSERT INTO app.agent_threads
           (thread_id, home_id, member_id, created_at, last_seen_at)
           VALUES (%s, %s, %s, %s, %s)
           ON CONFLICT (thread_id) DO UPDATE
             SET last_seen_at = GREATEST(app.agent_threads.last_seen_at, EXCLUDED.last_seen_at)
           WHERE app.agent_threads.home_id = EXCLUDED.home_id
             AND app.agent_threads.member_id IS NOT DISTINCT FROM EXCLUDED.member_id
           RETURNING thread_id""",
        (
            claims.thread_id,
            claims.home_id,
            claims.member_id,
            timestamp,
            timestamp,
        ),
    ).fetchone()
    if row is None:
        raise SessionIdentityError(
            "LangGraph thread is already registered to another home or member"
        )
    if row[0] != claims.thread_id:
        raise RuntimeError("Postgres returned an invalid registered thread identifier")
