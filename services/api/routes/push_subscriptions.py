"""Authenticated browser push subscription registration and removal."""

from __future__ import annotations

import base64
import binascii
import ipaddress
import logging
from datetime import UTC, datetime
from urllib.parse import urlsplit
from uuid import UUID

from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import FastAPI, HTTPException, Request
from psycopg import connect
from pydantic import BaseModel, ConfigDict, field_validator
from services.api.authentication import trusted_user_id
from services.api.settings import Settings

from suresight_core.channels.push_subscriptions import (
    create_push_subscription,
    remove_push_subscription,
)
from suresight_core.domain.errors import SureSightError

logger = logging.getLogger(__name__)


class PushSubscriptionInput(BaseModel):
    """Client subscription details; member identity always comes from the session."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    home_id: UUID
    endpoint: str
    p256dh: str
    auth: str

    @field_validator("endpoint")
    @classmethod
    def require_secure_endpoint(cls, value: str) -> str:
        return _require_secure_endpoint(value)

    @field_validator("p256dh")
    @classmethod
    def validate_public_key(cls, value: str) -> str:
        decoded = _decode_key(value)
        if len(decoded) != 65:
            raise ValueError("p256dh must contain a P-256 public point")
        try:
            ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), decoded)
        except ValueError as error:
            raise ValueError("p256dh must contain a valid P-256 public point") from error
        return value

    @field_validator("auth")
    @classmethod
    def validate_auth_secret(cls, value: str) -> str:
        if len(_decode_key(value)) != 16:
            raise ValueError("auth must contain a 16-byte secret")
        return value


class PushSubscriptionRemoval(BaseModel):
    """Client endpoint identifier for removing its current subscription."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    home_id: UUID
    endpoint: str

    @field_validator("endpoint")
    @classmethod
    def require_secure_endpoint(cls, value: str) -> str:
        return _require_secure_endpoint(value)


def register_push_subscription_routes(app: FastAPI, settings: Settings) -> None:
    """Register authenticated operations for browser push subscriptions."""

    @app.post("/push/subscriptions", status_code=201)
    def register_subscription(
        body: PushSubscriptionInput,
        request: Request,
    ) -> dict[str, str]:
        user_id = trusted_user_id(request)
        with connect(
            settings.database_url,
            autocommit=True,
            prepare_threshold=None,
        ) as connection:
            try:
                with connection.transaction():
                    subscription_id = create_push_subscription(
                        connection,
                        user_id=user_id,
                        home_id=body.home_id,
                        endpoint=body.endpoint,
                        p256dh_key=body.p256dh,
                        auth_secret=body.auth,
                        now=datetime.now(UTC),
                    )
            except SureSightError as error:
                raise _http_error(error) from error
            except Exception as error:
                logger.exception(
                    "push_subscription_registration_failed",
                    extra={"event": "push_subscription_registration_failed"},
                )
                raise HTTPException(
                    status_code=500, detail="Push subscription could not be saved"
                ) from error
        return {"subscription_id": str(subscription_id)}

    @app.delete("/push/subscriptions")
    def remove_subscription(
        body: PushSubscriptionRemoval,
        request: Request,
    ) -> dict[str, bool]:
        user_id = trusted_user_id(request)
        with connect(
            settings.database_url,
            autocommit=True,
            prepare_threshold=None,
        ) as connection:
            try:
                with connection.transaction():
                    removed = remove_push_subscription(
                        connection,
                        user_id=user_id,
                        home_id=body.home_id,
                        endpoint=body.endpoint,
                    )
            except SureSightError as error:
                raise _http_error(error) from error
            except Exception as error:
                logger.exception(
                    "push_subscription_removal_failed",
                    extra={"event": "push_subscription_removal_failed"},
                )
                raise HTTPException(
                    status_code=500, detail="Push subscription could not be removed"
                ) from error
        return {"removed": removed}


def _require_secure_endpoint(value: str) -> str:
    parsed = urlsplit(value)
    if (
        len(value) > 4096
        or parsed.scheme != "https"
        or parsed.hostname is None
        or parsed.username is not None
    ):
        raise ValueError("endpoint must be a valid HTTPS push URL")
    hostname = parsed.hostname.lower()
    if hostname == "localhost" or hostname.endswith((".localhost", ".local")):
        raise ValueError("endpoint must use a public push-service host")
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        address = None
    if address is not None and not address.is_global:
        raise ValueError("endpoint must use a public push-service host")
    return value


def _decode_key(value: str) -> bytes:
    allowed = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    if not value or any(character not in allowed for character in value):
        raise ValueError("Push key must be unpadded base64url")
    try:
        return base64.b64decode(
            value + "=" * (-len(value) % 4),
            altchars=b"-_",
            validate=True,
        )
    except (ValueError, binascii.Error) as error:
        raise ValueError("Push key must be unpadded base64url") from error


def _http_error(error: SureSightError) -> HTTPException:
    status_code = 403 if error.code == "FORBIDDEN_ROLE" else 409
    return HTTPException(status_code=status_code, detail=error.code)
