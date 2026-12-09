"""Database revalidation for signed MCP session identities."""

from __future__ import annotations

from psycopg import Connection

from suresight_core.authz.session_tokens import SessionClaims, SessionIdentityError


def verify_membership(
    connection: Connection[tuple[object, ...]],
    claims: SessionClaims,
) -> SessionClaims:
    """Require the signed member, role, and look-in permission to remain current."""
    if claims.role == "system_agent":
        return claims
    if claims.user_id is None or claims.member_id is None:
        raise SessionIdentityError("Member session is missing its user or member identity")

    if claims.home_id is None:
        row = connection.execute(
            """
            SELECT member.role, member.can_look_in
            FROM app.members AS member
            JOIN app.homes AS home ON home.id = member.home_id
            WHERE member.id = %s AND member.user_id = %s
              AND member.invite_status = 'accepted'
            """,
            (claims.member_id, claims.user_id),
        ).fetchone()
    else:
        row = connection.execute(
            """
            SELECT member.role, member.can_look_in
            FROM app.members AS member
            JOIN app.homes AS home ON home.id = member.home_id
            WHERE member.id = %s AND member.user_id = %s
              AND member.invite_status = 'accepted' AND member.home_id = %s
            """,
            (claims.member_id, claims.user_id, claims.home_id),
        ).fetchone()
    if row is None:
        raise SessionIdentityError("Session member is no longer active in this home")
    role = row[0]
    can_look_in = row[1]
    if not isinstance(role, str) or role != claims.role:
        raise SessionIdentityError("Session role no longer matches current membership")
    if not isinstance(can_look_in, bool) or can_look_in != claims.can_look_in:
        raise SessionIdentityError("Session look-in permission no longer matches membership")
    return claims
