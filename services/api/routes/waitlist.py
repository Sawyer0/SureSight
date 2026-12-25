"""Public landing waitlist endpoints backed by Postgres and isolated Resend delivery."""

from __future__ import annotations

import logging
import re
import secrets
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Literal, Protocol
from urllib.parse import quote, urlsplit
from uuid import uuid4

from fastapi import Body, FastAPI, HTTPException, Request
from psycopg import Connection, connect
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from services.api.authentication import require_session_key
from services.api.login_challenges import private_digest, reserve_rate_limit
from services.api.settings import Settings
from services.api.waitlist_security import (
    issue_noop_survey_token,
    verify_noop_survey_token,
    verify_turnstile_token,
    waitlist_client_ip,
    waitlist_token_digest,
)

from suresight_core.channels.delivery_types import ProviderReceipt

logger = logging.getLogger(__name__)
_EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_SURVEY_TOKEN_LIFETIME = timedelta(hours=24)
_IP_HOURLY_CAP = 10
_EMAIL_HOURLY_CAP = 3
_MAX_UTM_LENGTH = 120
_MAX_REFERRER_LENGTH = 300
_RATE_LIMIT_DETAIL = "That's a lot of tries in a row. Please wait a few minutes and try again."
_UNSUBSCRIBE_BODY = Body(default={})

RingCameraType = Literal["doorbell", "outdoor", "indoor", "battery", "wired", "not_sure"]
AlexaUsage = Literal["yes", "no", "considering"]
TopPriority = Literal["package_waiting", "camera_health", "fewer_alerts", "plain_english_answers"]
MascotSeason = Literal["neutral", "holiday"]

TurnstileVerifier = Callable[[str | None, str, str], bool]


class WaitlistEmailSender(Protocol):
    """Provider operation for isolated waitlist confirmation emails."""

    def send_waitlist_confirmation(
        self,
        email: str,
        unsubscribe_url: str,
        connection: Connection[tuple[object, ...]],
        daily_cap: int,
        usage_day: date | None = None,
    ) -> ProviderReceipt:
        """Send one waitlist confirmation email with an isolated daily cap."""
        ...


class WaitlistJoinRequest(BaseModel):
    """Strictly validated Step 1 waitlist signup payload."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    email: str = Field(min_length=3, max_length=320)
    honeypot: str | None = Field(default=None, max_length=256)
    turnstile_token: str | None = Field(default=None, max_length=4096)
    utm_source: str | None = Field(default=None, max_length=256)
    utm_medium: str | None = Field(default=None, max_length=256)
    utm_campaign: str | None = Field(default=None, max_length=256)
    referrer: str | None = Field(default=None, max_length=1024)
    mascot_season: MascotSeason = "neutral"

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        normalized = value.strip().lower()
        if len(normalized) > 254 or not _EMAIL_PATTERN.fullmatch(normalized):
            raise ValueError("Enter a valid email address")
        return normalized

    @field_validator("utm_source", "utm_medium", "utm_campaign")
    @classmethod
    def sanitize_utm(cls, value: str | None) -> str | None:
        if value is None:
            return None
        trimmed = value.strip()
        if not trimmed:
            return None
        return trimmed[:_MAX_UTM_LENGTH]

    @field_validator("referrer")
    @classmethod
    def sanitize_referrer(cls, value: str | None) -> str | None:
        if value is None:
            return None
        trimmed = value.strip()
        if not trimmed:
            return None
        parsed = urlsplit(trimmed)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return None
        host = parsed.hostname
        if parsed.port is not None:
            host = f"{host}:{parsed.port}"
        cleaned = f"{parsed.scheme}://{host}{parsed.path}"
        return cleaned[:_MAX_REFERRER_LENGTH]


class WaitlistSurveyRequest(BaseModel):
    """Strictly validated Step 2 optional tap-survey update payload."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    survey_token: str = Field(min_length=16, max_length=512)
    ring_camera_types: list[RingCameraType] = Field(default_factory=lambda: [], max_length=6)
    uses_alexa: AlexaUsage | None = None
    top_priority: TopPriority | None = None

    @field_validator("ring_camera_types")
    @classmethod
    def deduplicate_camera_types(cls, value: list[RingCameraType]) -> list[RingCameraType]:
        return list(dict.fromkeys(value))


class WaitlistUnsubscribeRequest(BaseModel):
    """Strictly validated self-serve waitlist removal payload."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    token: str = Field(min_length=16, max_length=512)

    @field_validator("token")
    @classmethod
    def strip_token(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 16:
            raise ValueError("A valid unsubscribe token is required")
        return cleaned


def register_waitlist_routes(
    app: FastAPI,
    settings: Settings,
    email_sender: WaitlistEmailSender | None = None,
    turnstile_verifier: TurnstileVerifier | None = None,
) -> None:
    """Register POST /waitlist, PATCH /waitlist/survey, and POST /waitlist/unsubscribe."""
    if settings.waitlist_origin is None:
        logger.warning("waitlist_origin_unset_cors_and_confirmations_disabled")
    key = (
        settings.web_session_signing_key.get_secret_value().encode("utf-8")
        if settings.web_session_signing_key is not None
        else None
    )
    if key is not None and len(key) < 32:
        key = None
    expected_hostname = (
        urlsplit(settings.waitlist_origin).hostname if settings.waitlist_origin else None
    )
    verifier: TurnstileVerifier = turnstile_verifier or (
        lambda token, secret, remote_ip: verify_turnstile_token(
            token, secret, remote_ip, expected_hostname=expected_hostname
        )
    )

    app.add_api_route(
        "/waitlist",
        _join_endpoint(settings, key, email_sender, verifier),
        methods=["POST"],
        status_code=202,
    )
    app.add_api_route(
        "/waitlist/survey",
        _survey_endpoint(settings, key),
        methods=["PATCH"],
        status_code=200,
    )
    app.add_api_route(
        "/waitlist/unsubscribe",
        _unsubscribe_endpoint(settings, key),
        methods=["POST"],
        status_code=200,
    )


def _join_endpoint(
    settings: Settings,
    key: bytes | None,
    email_sender: WaitlistEmailSender | None,
    verifier: TurnstileVerifier,
) -> Callable[[WaitlistJoinRequest, Request], dict[str, str]]:
    def join_waitlist(body: WaitlistJoinRequest, request: Request) -> dict[str, str]:
        session_key = require_session_key(key)
        now = datetime.now(UTC)
        if body.honeypot and body.honeypot.strip():
            return {"status": "joined", "survey_token": issue_noop_survey_token(session_key, now)}

        client_ip = waitlist_client_ip(request, settings.waitlist_trusted_proxy_networks)
        with (
            connect(settings.database_url, autocommit=True, prepare_threshold=None) as conn,
            conn.transaction(),
        ):
            ip_ok = reserve_rate_limit(
                conn,
                "waitlist_ip",
                private_digest(session_key, client_ip),
                now,
                _IP_HOURLY_CAP,
            )
        if not ip_ok:
            raise HTTPException(status_code=429, detail=_RATE_LIMIT_DETAIL)

        if settings.turnstile_secret_key is not None:
            secret = settings.turnstile_secret_key.get_secret_value()
            if not verifier(body.turnstile_token, secret, client_ip):
                raise HTTPException(
                    status_code=400,
                    detail={
                        "code": "turnstile_failed",
                        "message": "Please finish the quick check above and try again.",
                    },
                )

        survey_token = secrets.token_urlsafe(32)
        unsubscribe_token = secrets.token_urlsafe(32)
        survey_hash = waitlist_token_digest(session_key, "survey", survey_token)
        unsubscribe_hash = waitlist_token_digest(session_key, "unsubscribe", unsubscribe_token)

        with (
            connect(settings.database_url, autocommit=True, prepare_threshold=None) as conn,
            conn.transaction(),
        ):
            email_ok = reserve_rate_limit(
                conn,
                "waitlist_email",
                private_digest(session_key, body.email),
                now,
                _EMAIL_HOURLY_CAP,
            )
            if not email_ok:
                return {
                    "status": "joined",
                    "survey_token": issue_noop_survey_token(session_key, now),
                }
            inserted = conn.execute(
                """INSERT INTO app.waitlist_signups (
                       id, email, utm_source, utm_medium, utm_campaign, referrer,
                       mascot_season, survey_token_hash, survey_token_expires_at,
                       unsubscribe_token_hash, created_at, updated_at
                   )
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT (email) DO NOTHING
                   RETURNING id""",
                (
                    uuid4(),
                    body.email,
                    body.utm_source,
                    body.utm_medium,
                    body.utm_campaign,
                    body.referrer,
                    body.mascot_season,
                    survey_hash,
                    now + _SURVEY_TOKEN_LIFETIME,
                    unsubscribe_hash,
                    now,
                    now,
                ),
            ).fetchone()

        if inserted is None:
            return {
                "status": "joined",
                "survey_token": issue_noop_survey_token(session_key, now),
            }

        _send_confirmation_best_effort(
            settings, email_sender, body.email, unsubscribe_token, now.date()
        )
        return {"status": "joined", "survey_token": survey_token}

    return join_waitlist


def _survey_endpoint(
    settings: Settings, key: bytes | None
) -> Callable[[WaitlistSurveyRequest, Request], dict[str, str]]:
    def update_waitlist_survey(body: WaitlistSurveyRequest, request: Request) -> dict[str, str]:
        session_key = require_session_key(key)
        now = datetime.now(UTC)
        client_ip = waitlist_client_ip(request, settings.waitlist_trusted_proxy_networks)
        with connect(settings.database_url, autocommit=True, prepare_threshold=None) as conn:
            with conn.transaction():
                if not reserve_rate_limit(
                    conn,
                    "waitlist_ip",
                    private_digest(session_key, client_ip),
                    now,
                    _IP_HOURLY_CAP,
                ):
                    raise HTTPException(status_code=429, detail=_RATE_LIMIT_DETAIL)
            if verify_noop_survey_token(session_key, body.survey_token, now):
                return {"status": "saved"}
            survey_hash = waitlist_token_digest(session_key, "survey", body.survey_token)
            with conn.transaction():
                updated = conn.execute(
                    """UPDATE app.waitlist_signups
                       SET ring_camera_types = %s,
                           uses_alexa = %s,
                           top_priority = %s,
                           updated_at = %s
                       WHERE survey_token_hash = %s
                         AND survey_token_expires_at > %s
                       RETURNING id""",
                    (
                        body.ring_camera_types,
                        body.uses_alexa,
                        body.top_priority,
                        now,
                        survey_hash,
                        now,
                    ),
                ).fetchone()
        if updated is None:
            raise HTTPException(
                status_code=401,
                detail="This survey session expired, but your spot is still saved.",
            )
        return {"status": "saved"}

    return update_waitlist_survey


def _unsubscribe_endpoint(
    settings: Settings, key: bytes | None
) -> Callable[[Request, dict[str, object]], dict[str, str]]:
    def unsubscribe_waitlist(
        request: Request,
        body: dict[str, object] = _UNSUBSCRIBE_BODY,
    ) -> dict[str, str]:
        session_key = require_session_key(key)
        now = datetime.now(UTC)
        client_ip = waitlist_client_ip(request, settings.waitlist_trusted_proxy_networks)
        with connect(settings.database_url, autocommit=True, prepare_threshold=None) as conn:
            with conn.transaction():
                if not reserve_rate_limit(
                    conn,
                    "waitlist_ip",
                    private_digest(session_key, client_ip),
                    now,
                    _IP_HOURLY_CAP,
                ):
                    raise HTTPException(status_code=429, detail=_RATE_LIMIT_DETAIL)
            try:
                parsed = WaitlistUnsubscribeRequest.model_validate(body)
            except ValidationError:
                raise HTTPException(
                    status_code=400, detail="A valid unsubscribe token is required"
                ) from None
            unsubscribe_hash = waitlist_token_digest(session_key, "unsubscribe", parsed.token)
            with conn.transaction():
                conn.execute(
                    "DELETE FROM app.waitlist_signups WHERE unsubscribe_token_hash = %s",
                    (unsubscribe_hash,),
                )
        return {"status": "removed"}

    return unsubscribe_waitlist


def _send_confirmation_best_effort(
    settings: Settings,
    email_sender: WaitlistEmailSender | None,
    email: str,
    unsubscribe_token: str,
    usage_day: date,
) -> None:
    if email_sender is None or settings.waitlist_origin is None:
        return
    unsubscribe_url = (
        f"{settings.waitlist_origin}/unsubscribe.html?token={quote(unsubscribe_token, safe='')}"
    )
    try:
        with connect(
            settings.database_url, autocommit=True, prepare_threshold=None
        ) as mail_connection:
            receipt = email_sender.send_waitlist_confirmation(
                email,
                unsubscribe_url,
                mail_connection,
                daily_cap=settings.waitlist_email_daily_cap,
                usage_day=usage_day,
            )
    except Exception:
        logger.exception("waitlist_confirmation_send_failed")
        return
    if receipt.state != "sent":
        logger.warning(
            "waitlist_confirmation_not_sent",
            extra={"error_code": receipt.error_code or "unknown"},
        )
