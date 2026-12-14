"""Camera selection uses one documented classifier and Ring plan coverage."""

from typing import cast

import pytest

from ring_sandbox import RingVerificationTag, ring_behavior_suite
from suresight_core.billing.subscriptions import RingSubscriptionsResponse
from suresight_core.domain.errors import SureSightError
from suresight_core.ring.client import RingClient
from suresight_core.ring.device_discovery import (
    RingCameraCandidate,
    discover_camera_candidates,
    discover_cameras,
    is_ring_camera,
)

pytestmark = ring_behavior_suite(RingVerificationTag.ASSUMED)


class InventoryClient:
    """Return one camera and one ambiguous device from a Ring compound document."""

    def __init__(self) -> None:
        self.paths: list[str] = []

    def request_json(self, method: str, path: str) -> object:
        self.paths.append(path)
        assert method == "GET"
        if path == "/v1/devices/camera-id/status":
            return {"data": {"type": "device-status", "attributes": {"online": True}}}
        if path == "/v1/devices/camera-id/configurations":
            return {
                "data": {
                    "type": "device-configurations",
                    "attributes": {"e2e_encryption": {"enabled": False}},
                }
            }
        return {
            "data": [
                {
                    "type": "devices",
                    "id": "camera-id",
                    "attributes": {"name": "Entry"},
                    "relationships": {
                        "location": {"data": {"id": "location-a"}},
                        "capabilities": {"data": {"id": "cap-camera"}},
                    },
                },
                {
                    "type": "devices",
                    "id": "ambiguous-id",
                    "attributes": {"name": "Unknown"},
                    "relationships": {
                        "location": {"data": {"id": "location-b"}},
                        "capabilities": {"data": {"id": "cap-unknown"}},
                    },
                },
            ],
            "included": [
                {
                    "type": "device-capabilities",
                    "id": "cap-camera",
                    "attributes": {"video": {"max_resolution": 1080, "codecs": ["AVC"]}},
                },
                {
                    "type": "device-capabilities",
                    "id": "cap-unknown",
                    "attributes": {"motion_detection": {"supported": True}},
                },
            ],
        }


def test_replaceable_camera_classifier_requires_video_fields() -> None:
    """Only complete video capability metadata classifies a camera."""
    assert is_ring_camera({"video": {"max_resolution": 1080, "codecs": ["AVC"]}})
    assert not is_ring_camera({"video": {"max_resolution": 1080}})
    assert not is_ring_camera({"video": {"max_resolution": 0, "codecs": ["AVC"]}})
    assert not is_ring_camera({"video": {"max_resolution": 1080, "codecs": []}})
    assert not is_ring_camera({"motion_detection": {"supported": True}})
    assert not is_ring_camera(None)


def test_device_candidates_request_capabilities_and_exclude_ambiguous_records() -> None:
    """Camera discovery requests capabilities and omits ambiguous inventory rows."""
    client = InventoryClient()
    cameras = discover_camera_candidates(client)  # type: ignore[arg-type]
    ring_client = cast(RingClient, client)
    assert client.paths == ["/v1/devices?include=capabilities,status"]
    assert [(camera.ring_device_id, camera.location_id) for camera in cameras] == [
        ("camera-id", "location-a")
    ]
    discovered = discover_cameras(
        ring_client,
        frozenset({"camera-id"}),
        candidates=cameras,
    )
    assert discovered[0].is_camera is True
    assert client.paths[-2:] == [
        "/v1/devices/camera-id/status",
        "/v1/devices/camera-id/configurations",
    ]
    with pytest.raises(SureSightError, match="not available"):
        discover_cameras(
            ring_client,
            frozenset({"ambiguous-id"}),
            candidates=cameras,
        )


def test_subscription_union_covers_device_and_location_scopes() -> None:
    """Active direct and location entitlements cover cameras as a union."""
    subscriptions = RingSubscriptionsResponse.model_validate(
        {
            "data": [
                {
                    "type": "subscriptions",
                    "id": "device-sub",
                    "attributes": {"sub_type": "paid", "status": "active", "plan_id": "p1"},
                    "relationships": {
                        "devices": {"data": [{"type": "devices", "id": "camera-a"}]},
                        "locations": {"data": []},
                    },
                },
                {
                    "type": "subscriptions",
                    "id": "location-sub",
                    "attributes": {"sub_type": "trial", "status": "active", "plan_id": None},
                    "relationships": {
                        "devices": {"data": []},
                        "locations": {"data": [{"type": "location", "id": "location-b"}]},
                    },
                },
                {
                    "type": "subscriptions",
                    "id": "inactive-sub",
                    "attributes": {"sub_type": "paid", "status": "inactive", "plan_id": "p2"},
                    "relationships": {
                        "devices": {"data": [{"type": "devices", "id": "camera-c"}]},
                        "locations": {"data": []},
                    },
                },
            ]
        }
    )
    candidates = [
        RingCameraCandidate(ring_device_id="camera-a", location_id="uncovered", name="A"),
        RingCameraCandidate(ring_device_id="camera-b", location_id="location-b", name="B"),
        RingCameraCandidate(ring_device_id="camera-c", location_id="uncovered", name="C"),
    ]
    assert subscriptions.covered_camera_ids(candidates) == frozenset({"camera-a", "camera-b"})
