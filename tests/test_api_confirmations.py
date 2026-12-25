"""The verified holder change-request workflow has authenticated confirmation routes."""

# openspec/changes/pivot-ring-alexa-camera-health/specs/single-holder-home-account/spec.md

from __future__ import annotations

import anyio
import httpx
from fastapi.routing import APIRoute
from services.api.main import create_app
from services.api.settings import Settings


def test_confirmation_api_routes_are_mounted() -> None:
    """Change requests expose authenticated details and response routes."""
    app = create_app(
        Settings(
            database_url="postgresql://localhost/test",
            app_alembic_head="test-head",
        )
    )
    paths = {route.path for route in app.routes if isinstance(route, APIRoute)}

    assert "/confirm/{confirmation_id}" in paths


def test_home_name_put_supports_credentialed_web_cors_preflight() -> None:
    """OpenSpec ring-passwordless-linking: cross-origin holder rename is preflighted."""
    settings = Settings(
        database_url="postgresql://localhost/test",
        app_alembic_head="test-head",
        app_origin="https://web.example.test",
    )

    async def preflight() -> httpx.Response:
        transport = httpx.ASGITransport(app=create_app(settings))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.options(
                "/homes/11111111-1111-4111-8111-111111111111/name",
                headers={
                    "Origin": "https://web.example.test",
                    "Access-Control-Request-Method": "PUT",
                    "Access-Control-Request-Headers": "content-type",
                },
            )

    response = anyio.run(preflight)
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "https://web.example.test"
    assert response.headers["access-control-allow-credentials"] == "true"
    assert "PUT" in response.headers["access-control-allow-methods"]
