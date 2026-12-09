"""Real-Postgres tests for verified-identity push subscription ownership."""

from __future__ import annotations

import base64
from collections.abc import Iterator
from uuid import UUID, uuid4

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg import connect
from pydantic import ValidationError
from services.api.routes.push_subscriptions import (
    PushSubscriptionInput,
    PushSubscriptionRemoval,
    register_push_subscription_routes,
)
from services.api.settings import Settings
from starlette.middleware.base import RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response

from database_settings import DatabaseSettings


def _dsn() -> str:
    return DatabaseSettings.load().database_url


@pytest.fixture
def push_identity() -> Iterator[tuple[UUID, UUID, UUID]]:
    user_id, home_id, member_id = uuid4(), uuid4(), uuid4()
    with connect(_dsn()) as connection:
        connection.execute(
            "INSERT INTO app.users (id, email) VALUES (%s, %s)",
            (user_id, f"{user_id}@test.invalid"),
        )
        connection.execute(
            "INSERT INTO app.homes (id, holder_user_id, name) VALUES (%s, %s, 'Push test')",
            (home_id, user_id),
        )
        connection.execute(
            """INSERT INTO app.members
               (id, home_id, user_id, short_ref, display_name, role, invite_status)
               VALUES (%s, %s, %s, 'm-push', 'Push holder', 'holder', 'accepted')""",
            (member_id, home_id, user_id),
        )
    yield user_id, home_id, member_id
    with connect(_dsn()) as connection:
        connection.execute("DELETE FROM app.homes WHERE id = %s", (home_id,))
        connection.execute("DELETE FROM app.users WHERE id = %s", (user_id,))


def test_push_subscription_input_rejects_untrusted_identity_fields() -> None:
    public_key = (
        ec.generate_private_key(ec.SECP256R1())
        .public_key()
        .public_bytes(
            serialization.Encoding.X962,
            serialization.PublicFormat.UncompressedPoint,
        )
    )
    encoded_public = base64.urlsafe_b64encode(public_key).rstrip(b"=").decode("ascii")
    encoded_auth = base64.urlsafe_b64encode(b"a" * 16).rstrip(b"=").decode("ascii")
    with pytest.raises(ValidationError):
        PushSubscriptionInput.model_validate(
            {
                "home_id": str(uuid4()),
                "member_id": str(uuid4()),
                "endpoint": "https://push.example.test/send/1",
                "p256dh": encoded_public,
                "auth": encoded_auth,
            }
        )


def test_push_subscription_removal_accepts_only_home_and_endpoint() -> None:
    home_id, endpoint = uuid4(), "https://push.example.test/send/1"
    removal = PushSubscriptionRemoval.model_validate(
        {"home_id": str(home_id), "endpoint": endpoint}
    )
    assert removal.home_id == home_id
    assert removal.endpoint == endpoint
    with pytest.raises(ValidationError):
        PushSubscriptionRemoval.model_validate(
            {
                "home_id": str(home_id),
                "endpoint": endpoint,
                "p256dh": "extra",
                "auth": "extra",
            }
        )


def test_push_subscription_registration_uses_verified_user_identity(
    push_identity: tuple[UUID, UUID, UUID],
) -> None:
    user_id, home_id, member_id = push_identity
    app = FastAPI()
    settings = Settings(database_url=_dsn(), app_alembic_head="test-head")
    register_push_subscription_routes(app, settings)

    @app.middleware("http")
    async def attach_test_session(request: Request, call_next: RequestResponseEndpoint) -> Response:
        request.state.user_id = user_id
        return await call_next(request)

    client = TestClient(app)
    public_key = (
        ec.generate_private_key(ec.SECP256R1())
        .public_key()
        .public_bytes(
            serialization.Encoding.X962,
            serialization.PublicFormat.UncompressedPoint,
        )
    )
    encoded_public = base64.urlsafe_b64encode(public_key).rstrip(b"=").decode("ascii")
    encoded_auth = base64.urlsafe_b64encode(b"a" * 16).rstrip(b"=").decode("ascii")
    payload = {
        "home_id": str(home_id),
        "endpoint": "https://push.example.test/send/1",
        "p256dh": encoded_public,
        "auth": encoded_auth,
    }
    response = client.post("/push/subscriptions", json=payload)
    assert response.status_code == 201, response.text
    with connect(_dsn()) as connection:
        row = connection.execute(
            """SELECT member_id, p256dh_key, auth_secret FROM app.push_subscriptions
               WHERE endpoint = %s""",
            (payload["endpoint"],),
        ).fetchone()
    assert row == (member_id, encoded_public, encoded_auth)
    removal = {"home_id": payload["home_id"], "endpoint": payload["endpoint"]}
    removed = client.request("DELETE", "/push/subscriptions", json=removal)
    assert removed.status_code == 200, removed.text
    assert removed.json() == {"removed": True}
