"""Registration for passwordless authentication and phone verification."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from uuid import UUID

from fastapi import FastAPI, Request
from psycopg import connect
from services.api.login_challenges import EmailCodeSender, SmsChallengeSender
from services.api.routes.email_auth import register_email_auth_routes
from services.api.routes.phone_auth import register_phone_auth_routes
from services.api.settings import Settings
from services.api.web_sessions import authenticate_cookie
from starlette.types import ASGIApp, Receive, Scope, Send

COOKIE_NAME = "suresight_session"


class WebSessionAuthenticationMiddleware:
    """Verify browser sessions without blocking the ASGI event loop."""

    def __init__(self, app: ASGIApp, database_url: str, key: bytes | None) -> None:
        self._app = app
        self._database_url = database_url
        self._key = key

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and self._key is not None:
            request = Request(scope, receive)
            token = request.cookies.get(COOKIE_NAME)
            if token:
                user_id = await asyncio.to_thread(
                    _authenticate_cookie_from_database,
                    self._database_url,
                    token,
                    self._key,
                    datetime.now(UTC),
                )
                if user_id is not None:
                    scope.setdefault("state", {})["user_id"] = user_id
        await self._app(scope, receive, send)


def register_auth_routes(
    app: FastAPI,
    settings: Settings,
    email_sender: EmailCodeSender | None,
    sms_sender: SmsChallengeSender | None = None,
) -> None:
    """Register cookie verification and the public/authenticated auth routes."""
    key = (
        settings.web_session_signing_key.get_secret_value().encode("utf-8")
        if settings.web_session_signing_key is not None
        else None
    )
    if key is not None and len(key) < 32:
        key = None

    app.add_middleware(
        WebSessionAuthenticationMiddleware,
        database_url=settings.database_url,
        key=key,
    )
    register_email_auth_routes(app, settings, key, email_sender)
    register_phone_auth_routes(app, settings, key, sms_sender)


def _authenticate_cookie_from_database(
    database_url: str, token: str, key: bytes, now: datetime
) -> UUID | None:
    """Verify a browser cookie using a worker thread for its synchronous DB call."""
    with connect(database_url, autocommit=True, prepare_threshold=None) as connection:
        return authenticate_cookie(connection, token, key, now)
