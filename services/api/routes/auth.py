"""Registration for passwordless authentication and phone verification."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import FastAPI, Request, Response
from psycopg import connect
from services.api.routes.auth_common import EmailCodeSender, SmsChallengeSender
from services.api.routes.email_auth import register_email_auth_routes
from services.api.routes.phone_auth import register_phone_auth_routes
from services.api.settings import Settings
from services.api.web_sessions import authenticate_cookie
from starlette.middleware.base import RequestResponseEndpoint

COOKIE_NAME = "suresight_session"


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

    @app.middleware("http")
    async def authenticate_web_session(
        request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        token = request.cookies.get(COOKIE_NAME)
        if token and key is not None:
            with connect(settings.database_url, autocommit=True, prepare_threshold=None) as conn:
                user_id = authenticate_cookie(conn, token, key, datetime.now(UTC))
            if user_id is not None:
                request.state.user_id = user_id
        return await call_next(request)

    register_email_auth_routes(app, settings, key, email_sender)
    register_phone_auth_routes(app, settings, key, sms_sender)
