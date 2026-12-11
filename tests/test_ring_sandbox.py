"""Behavioral tests for the Ring sandbox and injectable local frame source."""

from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest
from fastapi import FastAPI

from ring_sandbox import FixtureFrameSource, RingSandboxState, RingVerificationTag


def test_ring_sandbox_tags_each_behavior_and_resets() -> None:
    """Requirement: RingSandboxState attaches an evidence tag to every behavior."""
    state = RingSandboxState()
    state.tag_behavior("media_missing", RingVerificationTag.DOC_VERIFIED, "Documented 404 case")
    state.tag_behavior("whep_timing", RingVerificationTag.ASSUMED, "Not verified on Ring kit")

    assert state.behaviors["media_missing"].tag is RingVerificationTag.DOC_VERIFIED
    assert state.behaviors["whep_timing"].tag is RingVerificationTag.ASSUMED
    state.reset()
    assert state.behaviors == {}


@pytest.mark.asyncio
async def test_ring_sandbox_tier1_uses_respx_and_local_frame_source() -> None:
    """Requirement: Tier 1 Ring adapter uses respx and deterministic frame bytes."""
    state = RingSandboxState()
    source = FixtureFrameSource(latest=b"fixture-frame")
    async with state.tier1() as sandbox:
        assert sandbox.http is not None
        assert sandbox.router is not None
        sandbox.router.get("https://ring.example.test/health").mock(
            return_value=httpx.Response(200, json={"status": "ok"})
        )
        response = await sandbox.http.get("https://ring.example.test/health")
        frame = await source.latest_in_range(
            "camera-1", datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 2, tzinfo=UTC)
        )
    assert response.json() == {"status": "ok"}
    assert frame == b"fixture-frame"


@pytest.mark.asyncio
async def test_ring_sandbox_tier2_binds_ephemeral_loopback_asgi_server() -> None:
    """Requirement: Tier 2 Ring sandbox serves ASGI on 127.0.0.1:0."""
    app = FastAPI()

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    async with RingSandboxState().tier2(app) as sandbox:
        assert sandbox.base_url is not None
        assert sandbox.base_url.startswith("http://127.0.0.1:")
        assert sandbox.http is not None
        response = await sandbox.http.get("/health")
    assert response.json() == {"status": "ok"}
