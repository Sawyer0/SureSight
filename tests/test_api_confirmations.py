"""OpenSpec single-holder-home-account: retired approval routes are absent."""

# openspec/changes/pivot-ring-alexa-camera-health/specs/single-holder-home-account/spec.md

from __future__ import annotations

from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from services.api.main import create_app
from services.api.settings import Settings

from database_settings import DatabaseSettings


def test_confirmation_api_routes_are_not_mounted() -> None:
    """single-holder-home-account §V1 surface: confirmations have no public routes."""
    app = create_app(
        Settings(
            database_url="postgresql://localhost/test",
            app_alembic_head="test-head",
        )
    )
    paths = {route.path for route in app.routes if isinstance(route, APIRoute)}

    assert "/confirm/{confirmation_id}" not in paths


def test_injected_settings_support_credentialed_web_cors() -> None:
    """Unrelated API configuration still permits credentialed web CORS."""
    settings = Settings(
        database_url=DatabaseSettings.load().database_url,
        app_alembic_head="test-head",
        app_origin="https://web.example.test",
    )
    with TestClient(create_app(settings)) as client:
        response = client.options(
            "/home/status",
            headers={
                "Origin": "https://web.example.test",
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "content-type",
            },
        )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "https://web.example.test"
    assert response.headers["access-control-allow-credentials"] == "true"
