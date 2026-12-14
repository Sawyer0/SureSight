"""API lifespan and V1 surface for Ring and single-holder-home-account."""

# openspec/changes/pivot-ring-alexa-camera-health/specs/single-holder-home-account/spec.md

from __future__ import annotations

import asyncio

import httpx
import pytest
from fastapi.routing import APIRoute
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
        Settings(
            database_url="postgresql://localhost/test",
            app_alembic_head="head",
            agent_internal_url=None,
            agent_internal_token=None,
        ),
        ring_settings=RingSettings.model_construct(
            static_egress_proxy_url=SecretStr("https://egress.example"),
        ),
    )

    async with app.router.lifespan_context(app):
        assert app.state.ring_http_client is not None
        assert proxy_urls == ["https://egress.example"]


@pytest.mark.asyncio
async def test_lifespan_without_ring_does_not_start_an_agent_client() -> None:
    app = api_main.create_app(
        Settings(
            database_url="postgresql://localhost/test",
            app_alembic_head="head",
            agent_internal_url=None,
            agent_internal_token=None,
        )
    )

    async with app.router.lifespan_context(app):
        assert not hasattr(app.state, "agent_http_client")
        assert not hasattr(app.state, "ring_http_client")


def test_v1_api_keeps_cut_household_workflows_absent_and_change_requests_available() -> None:
    """V1 removes household messaging while retaining holder chat and confirmation."""
    app = api_main.create_app(
        Settings(database_url="postgresql://localhost/test", app_alembic_head="head")
    )
    paths = {route.path for route in app.routes if isinstance(route, APIRoute)}

    assert "/home/status" in paths
    assert "/homes/{home_id}/camera-dashboard" in paths
    assert "/homes/{home_id}/cameras/{device_id}/accept-view" in paths
    assert "/homes/{home_id}/cameras/{device_id}/live-ticket" in paths
    assert "/homes/{home_id}/activity" in paths
    assert "/homes/{home_id}/checkins" not in paths
    assert "/homes/{home_id}/checkins/extra" not in paths
    assert "/homes/{home_id}/consent/virtual-sensors" in paths
    assert "/auth/phone-challenge" not in paths
    assert "/auth/phone-verify" not in paths
    assert "/sms/inbound" not in paths
    assert "/confirm/{confirmation_id}" in paths
    assert "/chat" in paths
    assert "/homes/{home_id}/package-watch/cameras/{device_id}" not in paths
    assert "/homes/{home_id}/package-watch/cameras" not in paths
    assert "/homes/{home_id}/package-watch/cameras/{device_id}/preview" not in paths
    assert "/homes/{home_id}/package-watch/clear" in paths
