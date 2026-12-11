"""API lifespan configuration for Ring's dedicated HTTP transport."""

from __future__ import annotations

import asyncio

import httpx
import pytest
from pydantic import SecretStr
from services.api import main as api_main
from services.api.settings import Settings

from ring_sandbox import RingVerificationTag, ring_behavior_suite
from suresight_core.ring.settings import RingSettings


@pytest.mark.asyncio
@ring_behavior_suite(RingVerificationTag.ASSUMED)
async def test_lifespan_routes_ring_http_client_through_static_egress_proxy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Assumed: Ring API traffic uses its configured static egress proxy."""
    proxy_urls: list[str | None] = []
    original_client = httpx.AsyncClient

    def create_client(
        *,
        timeout: httpx.Timeout,
        follow_redirects: bool,
        proxy: str | None = None,
    ) -> httpx.AsyncClient:
        proxy_urls.append(proxy)
        return original_client(
            timeout=timeout,
            follow_redirects=follow_redirects,
            proxy=proxy,
        )

    async def wait_for_shutdown(
        _: Settings,
        __: RingSettings,
        ___: httpx.AsyncClient,
        stop: asyncio.Event,
    ) -> None:
        await stop.wait()

    monkeypatch.setattr(api_main.httpx, "AsyncClient", create_client)
    monkeypatch.setattr(api_main, "run_live_camera_expiry_loop", wait_for_shutdown)
    app = api_main.create_app(
        Settings(database_url="postgresql://localhost/test", app_alembic_head="head"),
        ring_settings=RingSettings.model_construct(
            static_egress_proxy_url=SecretStr("https://egress.example"),
        ),
    )

    async with app.router.lifespan_context(app):
        assert app.state.ring_http_client is not app.state.agent_http_client
        assert proxy_urls == [None, "https://egress.example"]


@pytest.mark.asyncio
async def test_lifespan_without_ring_keeps_agent_client_only() -> None:
    app = api_main.create_app(
        Settings(database_url="postgresql://localhost/test", app_alembic_head="head")
    )

    async with app.router.lifespan_context(app):
        assert hasattr(app.state, "agent_http_client")
        assert not hasattr(app.state, "ring_http_client")
