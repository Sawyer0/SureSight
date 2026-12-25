"""First-party one-time email login endpoints."""

from __future__ import annotations

import hmac
import logging
import secrets
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import UUID, uuid4

from fastapi import FastAPI, HTTPException, Request, Response
from psycopg import Connection, connect
from services.api.authentication import require_session_key, trusted_user_id
from services.api.login_challenges import (
    EmailCodeSender,
    LoginRequest,
    LoginVerification,
    code_digest,
    private_digest,
    reserve_rate_limit,
    source_ip,
)
from services.api.settings import Settings
from services.api.web_sessions import create_session, revoke_cookie

logger = logging.getLogger(__name__)
COOKIE_NAME = "suresight_session"
_CODE_LIFETIME = timedelta(minutes=10)
_GENERIC_STATUS = "If the address can sign in, a code will be sent"


def register_email_auth_routes(
    app: FastAPI, settings: Settings, key: bytes | None, sender: EmailCodeSender | None
) -> None:
    """Register generic sign-in, verification, logout, and session inspection."""
    app.add_api_route(
        "/auth/login",
        _login_endpoint(settings, key, sender),
        methods=["POST"],
        status_code=202,
    )
    app.add_api_route("/auth/verify", _verify_endpoint(settings, key), methods=["POST"])
    app.add_api_route("/auth/logout", _logout_endpoint(settings), methods=["POST"], status_code=204)
    app.add_api_route("/auth/me", _me_endpoint(settings), methods=["GET"])


def _login_endpoint(
    settings: Settings, key: bytes | None, sender: EmailCodeSender | None
) -> Callable[[LoginRequest, Request], dict[str, str]]:
    def request_login_code(body: LoginRequest, request: Request) -> dict[str, str]:
        require_session_key(key)
        if sender is None:
            raise HTTPException(status_code=503, detail="Email sign-in is not configured")
        if key is None:
            raise RuntimeError("Authentication configuration validation failed")
        email, ip, now = body.email, source_ip(request), datetime.now(UTC)
        code_id, code = uuid4(), f"{secrets.randbelow(1_000_000):06d}"
        with (
            connect(settings.database_url, autocommit=True, prepare_threshold=None) as conn,
            conn.transaction(),
        ):
            limits_ok = reserve_rate_limit(
                conn, "email", private_digest(key, email), now, 5
            ) and reserve_rate_limit(conn, "ip", private_digest(key, ip), now, 20)
            if not limits_ok:
                return {"status": _GENERIC_STATUS}
            row = conn.execute(
                """INSERT INTO app.users (id, email, auth_subject)
                       VALUES (%s, %s, %s)
                       ON CONFLICT (email) DO UPDATE SET email = EXCLUDED.email
                       RETURNING id""",
                (uuid4(), email, f"email:{email}"),
            ).fetchone()
            if row is None or not isinstance(row[0], UUID):
                raise RuntimeError("Postgres did not return an auth user")
            user_id = row[0]
            conn.execute(
                """UPDATE app.email_login_codes SET consumed_at = %s
                       WHERE user_id = %s AND consumed_at IS NULL""",
                (now, user_id),
            )
            conn.execute(
                """INSERT INTO app.email_login_codes
                       (id, user_id, code_hash, requested_ip_hash, created_at, expires_at)
                       VALUES (%s, %s, %s, %s, %s, %s)""",
                (
                    code_id,
                    user_id,
                    code_digest(key, code_id, code),
                    private_digest(key, ip),
                    now,
                    now + _CODE_LIFETIME,
                ),
            )
        try:
            with connect(
                settings.database_url, autocommit=True, prepare_threshold=None
            ) as mail_connection:
                receipt = sender.send_code(email, code, mail_connection)
        except Exception:
            logger.exception("auth_email_code_send_failed")
            raise HTTPException(status_code=503, detail="Sign-in code could not be sent") from None
        if getattr(receipt, "state", None) != "sent":
            logger.warning(
                "auth_email_code_not_sent",
                extra={"error_code": getattr(receipt, "error_code", "unknown")},
            )
            raise HTTPException(status_code=503, detail="Sign-in code could not be sent")
        return {"status": _GENERIC_STATUS}

    return request_login_code


def _verify_endpoint(
    settings: Settings, key: bytes | None
) -> Callable[[LoginVerification, Request, Response], dict[str, str]]:
    def verify_login_code(
        body: LoginVerification, request: Request, response: Response
    ) -> dict[str, str]:
        require_session_key(key)
        if key is None:
            raise RuntimeError("Authentication configuration validation failed")
        now, user_id, matched = datetime.now(UTC), None, False
        with (
            connect(settings.database_url, autocommit=True, prepare_threshold=None) as conn,
            conn.transaction(),
        ):
            row = conn.execute(
                """SELECT code.id, code.user_id, code.code_hash
                       FROM app.email_login_codes code JOIN app.users user_row
                         ON user_row.id = code.user_id
                       WHERE user_row.email = %s AND code.consumed_at IS NULL
                         AND code.expires_at > %s
                       ORDER BY code.created_at DESC LIMIT 1 FOR UPDATE OF code""",
                (body.email, now),
            ).fetchone()
            if row is None or not isinstance(row[0], UUID) or not isinstance(row[1], UUID):
                raise HTTPException(status_code=400, detail="Code is invalid or expired")
            code_id, user_id, supplied = row
            if not isinstance(supplied, bytes):
                raise RuntimeError("Postgres returned an invalid code digest")
            matched = hmac.compare_digest(supplied, code_digest(key, code_id, body.code))
            if matched:
                _issue_cookie(conn, user_id, key, now, request, response)
                conn.execute(
                    "UPDATE app.email_login_codes SET consumed_at = %s WHERE id = %s",
                    (now, code_id),
                )
            else:
                conn.execute(
                    """UPDATE app.email_login_codes SET attempt_count = attempt_count + 1,
                           consumed_at = CASE WHEN attempt_count >= 4 THEN %s ELSE consumed_at END
                           WHERE id = %s""",
                    (now, code_id),
                )
        if user_id is None or not matched:
            raise HTTPException(status_code=400, detail="Code is invalid or expired")
        return {"user_id": str(user_id)}

    return verify_login_code


def _issue_cookie(
    conn: Connection[tuple[object, ...]],
    user_id: UUID,
    key: bytes,
    now: datetime,
    request: Request,
    response: Response,
) -> None:
    old_token = request.cookies.get(COOKIE_NAME)
    if old_token:
        revoke_cookie(conn, old_token, now)
    _, token, expires_at = create_session(conn, user_id, key, now)
    response.set_cookie(
        COOKIE_NAME,
        token,
        expires=expires_at,
        httponly=True,
        secure=True,
        samesite="lax",
        path="/",
    )
    request.state.user_id = user_id


def _logout_endpoint(settings: Settings) -> Callable[[Request, Response], Response]:
    def logout(request: Request, response: Response) -> Response:
        token = request.cookies.get(COOKIE_NAME)
        if token:
            with connect(settings.database_url, autocommit=True, prepare_threshold=None) as conn:
                revoke_cookie(conn, token, datetime.now(UTC))
        response.delete_cookie(COOKIE_NAME, path="/", httponly=True, secure=True, samesite="lax")
        response.status_code = 204
        return response

    return logout


def _me_endpoint(settings: Settings) -> Callable[[Request], dict[str, object]]:
    def current_user(request: Request) -> dict[str, object]:
        user_id = trusted_user_id(request)
        with connect(settings.database_url, autocommit=True, prepare_threshold=None) as conn:
            row = conn.execute(
                """SELECT user_row.email, COALESCE(jsonb_agg(jsonb_build_object(
                            'home_id', member_row.home_id, 'member_id', member_row.id,
                            'role', member_row.role,
                            'is_person_at_home', member_row.is_person_at_home
                          ) ORDER BY member_row.is_person_at_home DESC,
                                     member_row.home_id)
                            FILTER (WHERE member_row.id IS NOT NULL), '[]'::jsonb)
                   FROM app.users user_row LEFT JOIN app.members member_row
                     ON member_row.user_id = user_row.id
                    AND member_row.role = 'holder'
                    AND member_row.invite_status = 'accepted'
                    AND EXISTS (
                      SELECT 1 FROM app.homes AS home
                      WHERE home.id = member_row.home_id
                        AND home.holder_user_id = user_row.id
                    )
                   WHERE user_row.id = %s GROUP BY user_row.id""",
                (user_id,),
            ).fetchone()
        if row is None:
            raise HTTPException(status_code=401, detail="A verified user session is required")
        memberships: object = row[1]
        primary_home_id: object | None = None
        if isinstance(memberships, list) and memberships:
            first_membership = cast(list[object], memberships)[0]
            if isinstance(first_membership, dict):
                primary_home_id = cast(dict[str, object], first_membership).get("home_id")
        return {
            "user_id": str(user_id),
            "email": row[0],
            "home_id": primary_home_id,
            "memberships": memberships,
        }

    return current_user
