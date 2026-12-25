"""OpenSpec ring-passwordless-linking: holder-authorized home names."""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from fastapi import Request, Response
from fastapi.testclient import TestClient
from psycopg import connect
from services.api.main import create_app
from services.api.settings import Settings
from starlette.middleware.base import RequestResponseEndpoint

from database_settings import DatabaseSettings
from factories import HomeIdentity, create_home


@pytest.fixture
def home_identity() -> Iterator[HomeIdentity]:
    """Create one disposable home and remove it after the API behavior test."""
    database_url = DatabaseSettings.load().database_url
    with connect(database_url) as connection:
        identity = create_home(connection, home_name="Ring Home")
    yield identity
    with connect(database_url) as connection:
        connection.execute("DELETE FROM app.homes WHERE id = %s", (identity.home_id,))
        connection.execute(
            "DELETE FROM app.users WHERE id IN (%s, %s)",
            (identity.holder_user_id, identity.resident_user_id),
        )


def _client(user_id: UUID) -> TestClient:
    """Create an API test client with the supplied verified session principal."""
    app = create_app(
        Settings(
            database_url=DatabaseSettings.load().database_url,
            app_alembic_head="045_ring_passwordless_ip_scope",
        )
    )

    @app.middleware("http")
    async def verified_test_session(
        request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        request.state.user_id = user_id
        return await call_next(request)

    return TestClient(app)


def test_holder_can_save_home_name(
    home_identity: HomeIdentity,
) -> None:
    """A verified holder can rename the active home and read the saved value."""
    with _client(home_identity.holder_user_id) as client:
        response = client.put(f"/homes/{home_identity.home_id}/name", json={"name": "Lake House"})
    assert response.status_code == 200
    assert response.json() == {"name": "Lake House"}
    with connect(DatabaseSettings.load().database_url) as connection:
        assert connection.execute(
            "SELECT name FROM app.homes WHERE id = %s", (home_identity.home_id,)
        ).fetchone() == ("Lake House",)


@pytest.mark.parametrize("name", ["", "   ", "x" * 81])
def test_home_name_rejects_blank_or_overlong_values(
    home_identity: HomeIdentity,
    name: str,
) -> None:
    """Home-name validation rejects blank and overlong user input."""
    with _client(home_identity.holder_user_id) as client:
        response = client.put(f"/homes/{home_identity.home_id}/name", json={"name": name})
    assert response.status_code == 422
    with connect(DatabaseSettings.load().database_url) as connection:
        assert connection.execute(
            "SELECT name FROM app.homes WHERE id = %s", (home_identity.home_id,)
        ).fetchone() == ("Ring Home",)


def test_non_holder_cannot_change_home_name(
    home_identity: HomeIdentity,
) -> None:
    """A signed-in non-holder cannot change the holder's home name."""
    with _client(home_identity.resident_user_id) as client:
        response = client.put(
            f"/homes/{home_identity.home_id}/name", json={"name": "Changed by resident"}
        )
    assert response.status_code == 403
    with connect(DatabaseSettings.load().database_url) as connection:
        assert connection.execute(
            "SELECT name FROM app.homes WHERE id = %s", (home_identity.home_id,)
        ).fetchone() == ("Ring Home",)
