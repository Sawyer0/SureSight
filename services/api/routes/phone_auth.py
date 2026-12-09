"""Authenticated phone verification challenge endpoints."""

from __future__ import annotations

import hmac
import logging
import secrets
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from fastapi import FastAPI, HTTPException, Request
from psycopg import Connection, connect
from services.api.routes.auth_common import (
    PhoneChallengeRequest,
    PhoneChallengeVerification,
    SmsChallengeSender,
    code_digest,
    private_digest,
    source_ip,
    trusted_user,
)
from services.api.settings import Settings

logger = logging.getLogger(__name__)
_CODE_LIFETIME = timedelta(minutes=10)


def register_phone_auth_routes(
    app: FastAPI,
    settings: Settings,
    key: bytes | None,
    sender: SmsChallengeSender | None,
) -> None:
    """Register challenge endpoints; missing SMS configuration fails closed."""
    app.add_api_route(
        "/auth/phone-challenge",
        _challenge_endpoint(settings, key, sender),
        methods=["POST"],
        status_code=202,
    )
    app.add_api_route(
        "/auth/phone-verify",
        _verification_endpoint(settings, key),
        methods=["POST"],
    )


def _challenge_endpoint(
    settings: Settings, key: bytes | None, sender: SmsChallengeSender | None
) -> Callable[[PhoneChallengeRequest, Request], dict[str, str]]:
    def request_challenge(body: PhoneChallengeRequest, request: Request) -> dict[str, str]:
        user_id = trusted_user(request)
        _require_session_key(key)
        if key is None:
            raise RuntimeError("Authentication configuration validation failed")
        if sender is None:
            raise HTTPException(status_code=503, detail="SMS verification is not configured")
        ip, now = source_ip(request), datetime.now(UTC)
        challenge_id, code = uuid4(), f"{secrets.randbelow(1_000_000):06d}"
        with (
            connect(settings.database_url, autocommit=True, prepare_threshold=None) as conn,
            conn.transaction(),
        ):
            if not _reserve_phone_limit(conn, key, "phone", body.phone_e164, now):
                raise _rate_limit_error()
            if not _reserve_phone_limit(conn, key, "ip", ip, now):
                raise _rate_limit_error()
            if _phone_taken(conn, body.phone_e164, user_id):
                raise HTTPException(status_code=409, detail="Phone number is unavailable")
            conn.execute(
                """UPDATE app.phone_verification_challenges SET state = 'cancelled'
                       WHERE user_id = %s AND state = 'pending'""",
                (user_id,),
            )
            _store_challenge(conn, challenge_id, user_id, body.phone_e164, code, ip, key, now)
        _send_challenge(settings, sender, body.phone_e164, code, challenge_id)
        return {"status": "verification code sent"}

    return request_challenge


def _verification_endpoint(
    settings: Settings, key: bytes | None
) -> Callable[[PhoneChallengeVerification, Request], dict[str, str]]:
    def verify_challenge(body: PhoneChallengeVerification, request: Request) -> dict[str, str]:
        user_id, now, matched = trusted_user(request), datetime.now(UTC), False
        _require_session_key(key)
        if key is None:
            raise RuntimeError("Authentication configuration validation failed")
        with (
            connect(settings.database_url, autocommit=True, prepare_threshold=None) as conn,
            conn.transaction(),
        ):
            row = conn.execute(
                """SELECT id, phone_e164, code_hash
                       FROM app.phone_verification_challenges
                       WHERE user_id = %s AND state = 'pending' AND expires_at > %s
                       ORDER BY created_at DESC LIMIT 1 FOR UPDATE""",
                (user_id, now),
            ).fetchone()
            if row is None or not isinstance(row[0], UUID) or not isinstance(row[1], str):
                raise _invalid_code_error()
            challenge_id, phone, supplied = row
            if not isinstance(supplied, bytes):
                raise RuntimeError("Postgres returned an invalid phone code digest")
            matched = hmac.compare_digest(supplied, code_digest(key, challenge_id, body.code))
            if matched:
                conn.execute(
                    """UPDATE app.phone_verification_challenges
                           SET state = 'verified', verified_at = %s WHERE id = %s""",
                    (now, challenge_id),
                )
                conn.execute(
                    "UPDATE app.users SET phone_e164 = %s, updated_at = %s WHERE id = %s",
                    (phone, now, user_id),
                )
                conn.execute(
                    "UPDATE app.users SET phone_verified_at = %s, updated_at = %s WHERE id = %s",
                    (now, now, user_id),
                )
            else:
                _record_failed_attempt(conn, challenge_id)
        if not matched:
            raise _invalid_code_error()
        return {"status": "verified"}

    return verify_challenge


def _reserve_phone_limit(
    conn: Connection[tuple[object, ...]],
    key: bytes,
    scope: str,
    subject: str,
    now: datetime,
) -> bool:
    window = now.replace(minute=0, second=0, microsecond=0)
    row = conn.execute(
        """INSERT INTO app.phone_verification_rate_limits
           (scope, subject_hash, window_started_at, request_count)
           VALUES (%s, %s, %s, 1)
           ON CONFLICT (scope, subject_hash, window_started_at)
           DO UPDATE SET request_count = app.phone_verification_rate_limits.request_count + 1
           WHERE app.phone_verification_rate_limits.request_count < 5
           RETURNING request_count""",
        (scope, private_digest(key, subject), window),
    ).fetchone()
    return row is not None


def _phone_taken(conn: Connection[tuple[object, ...]], phone: str, user_id: UUID) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM app.users WHERE phone_e164 = %s AND id <> %s",
            (phone, user_id),
        ).fetchone()
        is not None
    )


def _store_challenge(
    conn: Connection[tuple[object, ...]],
    challenge_id: UUID,
    user_id: UUID,
    phone: str,
    code: str,
    ip: str,
    key: bytes,
    now: datetime,
) -> None:
    conn.execute(
        """INSERT INTO app.phone_verification_challenges
           (id, user_id, phone_e164, code_hash, requested_ip_hash, created_at, expires_at)
           VALUES (%s, %s, %s, %s, %s, %s, %s)""",
        (
            challenge_id,
            user_id,
            phone,
            code_digest(key, challenge_id, code),
            private_digest(key, ip),
            now,
            now + _CODE_LIFETIME,
        ),
    )


def _send_challenge(
    settings: Settings,
    sender: SmsChallengeSender,
    phone: str,
    code: str,
    challenge_id: UUID,
) -> None:
    try:
        receipt = sender.send_challenge_code(phone, code)
    except Exception as error:
        _cancel_challenge(settings, challenge_id)
        logger.exception("auth_phone_code_send_failed")
        raise HTTPException(
            status_code=503, detail="Phone verification code could not be sent"
        ) from error
    if getattr(receipt, "state", None) == "failed":
        _cancel_challenge(settings, challenge_id)
        raise HTTPException(status_code=503, detail="Phone verification code could not be sent")


def _record_failed_attempt(conn: Connection[tuple[object, ...]], challenge_id: UUID) -> None:
    conn.execute(
        """UPDATE app.phone_verification_challenges
           SET attempt_count = attempt_count + 1,
               state = CASE WHEN attempt_count >= 4 THEN 'locked' ELSE state END
           WHERE id = %s""",
        (challenge_id,),
    )


def _cancel_challenge(settings: Settings, challenge_id: UUID) -> None:
    with connect(settings.database_url, autocommit=True, prepare_threshold=None) as conn:
        conn.execute(
            "UPDATE app.phone_verification_challenges SET state = 'cancelled' WHERE id = %s",
            (challenge_id,),
        )


def _rate_limit_error() -> HTTPException:
    return HTTPException(status_code=429, detail="Please wait before requesting another code")


def _invalid_code_error() -> HTTPException:
    return HTTPException(status_code=400, detail="Code is invalid or expired")


def _require_session_key(key: bytes | None) -> None:
    if key is None or len(key) < 32:
        raise HTTPException(status_code=503, detail="Web authentication is not configured")
