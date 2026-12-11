"""Behavioral tests for the Ring sandbox and injectable local frame source."""

from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest
from fastapi import FastAPI

from ring_sandbox import (
    FixtureFrameSource,
    RingSandboxState,
    RingVerificationTag,
    references_ring_behavior,
    ring_behavior_suite,
)
from test_alexa_smart_home_client import (
    test_lwa_token_encryption_binds_link_kind_and_key_version as alexa_token_encryption_test,
)
from test_api_live_camera import (
    test_start_rejects_ticket_bound_to_another_signed_in_user as live_camera_auth_test,
)
from test_api_live_camera_expiry import (
    test_expiry_loop_deletes_due_location_and_marks_session_closed as live_camera_expiry_test,
)
from test_api_live_camera_stop import (
    test_non_owner_cannot_stop_another_members_live_session as live_camera_stop_test,
)
from test_whep_playground_smoke import (
    test_smoke_device_id_comes_from_ring_inventory as whep_smoke_inventory_test,
)

pytestmark = ring_behavior_suite(RingVerificationTag.ASSUMED)


def test_ring_sandbox_tags_each_behavior_and_resets() -> None:
    """Requirement: RingSandboxState attaches an evidence tag to every behavior."""
    state = RingSandboxState()
    state.declare_behavior("media_missing")
    state.tag_behavior("media_missing", RingVerificationTag.DOC_VERIFIED, "Documented 404 case")
    state.declare_behavior("whep_timing")
    state.tag_behavior("whep_timing", RingVerificationTag.ASSUMED, "Not verified on Ring kit")

    assert state.behaviors["media_missing"].tag is RingVerificationTag.DOC_VERIFIED
    assert state.behaviors["whep_timing"].tag is RingVerificationTag.ASSUMED
    state.check()
    state.reset()
    assert state.behaviors == {}


def test_ring_sandbox_rejects_untagged_behavior() -> None:
    """Every behavior declared in a sandbox must receive a verification tag."""
    state = RingSandboxState()
    state.declare_behavior("media_missing")

    with pytest.raises(AssertionError, match="media_missing"):
        state.check()


def test_ring_sandbox_rejects_tags_without_behavior_registration() -> None:
    """Evidence cannot be attached to a behavior the test never declared."""
    state = RingSandboxState()

    with pytest.raises(ValueError, match="must be declared"):
        state.tag_behavior("media_missing", RingVerificationTag.DOC_VERIFIED, "Documented 404 case")


def test_ring_behavior_detection_follows_live_camera_dependencies() -> None:
    """Discover Ring/WHEP behavior through referenced handlers and test helpers."""
    assert references_ring_behavior(live_camera_auth_test)
    assert references_ring_behavior(live_camera_expiry_test)
    assert references_ring_behavior(live_camera_stop_test)
    assert references_ring_behavior(whep_smoke_inventory_test)
    assert not references_ring_behavior(alexa_token_encryption_test)


@pytest.mark.asyncio
async def test_ring_sandbox_context_rejects_untagged_behavior() -> None:
    """A Tier 1 sandbox cannot finish with a declared untagged behavior."""
    state = RingSandboxState()
    state.declare_behavior("media_missing")

    with pytest.raises(AssertionError, match="media_missing"):
        async with state.tier1():
            assert state.behaviors == {}


@pytest.mark.asyncio
async def test_ring_sandbox_tier1_uses_respx_and_local_frame_source() -> None:
    """Requirement: Tier 1 Ring adapter uses respx and deterministic frame bytes."""
    state = RingSandboxState()
    state.declare_behavior("media_missing")
    state.tag_behavior("media_missing", RingVerificationTag.DOC_VERIFIED, "Documented 404 case")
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
    state = RingSandboxState()
    state.declare_behavior("whep_timing")
    state.tag_behavior("whep_timing", RingVerificationTag.ASSUMED, "Not verified on Ring kit")
    app = FastAPI()

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    async with state.tier2(app) as sandbox:
        assert sandbox.base_url is not None
        assert sandbox.base_url.startswith("http://127.0.0.1:")
        assert sandbox.http is not None
        response = await sandbox.http.get("/health")
    assert response.json() == {"status": "ok"}
