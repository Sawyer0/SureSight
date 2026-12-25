"""Camera selection uses one documented classifier and Ring plan coverage."""

from __future__ import annotations

from collections.abc import Iterable
from io import BytesIO
from typing import cast
from urllib.request import OpenerDirector
from uuid import uuid4

import pytest
from pydantic import SecretStr

from ring_sandbox import RingVerificationTag, ring_behavior_suite
from support_keys import SureSightTestKeys
from suresight_core.billing.subscriptions import RingSubscriptionsResponse
from suresight_core.domain.errors import SureSightError
from suresight_core.ring.client import RingClient
from suresight_core.ring.device_discovery import (
    RingCameraCandidate,
    RingDeviceCollection,
    discover_camera_candidates,
    discover_camera_inventory,
    discover_cameras,
    is_ring_camera,
)
from suresight_core.ring.settings import RingSettings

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


def test_replaceable_camera_classifier_requires_video_fields(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Only complete video capability metadata classifies a camera."""
    caplog.set_level("INFO")
    assert not is_ring_camera({"video": {"max_resolution": 1080}}, device_id="private-device-id")
    assert not is_ring_camera({"video": {"max_resolution": 0, "codecs": ["AVC"]}})
    assert not is_ring_camera({"video": {"max_resolution": 1080, "codecs": []}})
    assert not is_ring_camera({"motion_detection": {"supported": True}})
    assert not is_ring_camera(None)
    record = next(
        item
        for item in caplog.records
        if item.getMessage() == "ring_device_camera_classification_ambiguous"
    )
    extra = cast(dict[str, object], record.__dict__)
    assert extra["failed_check"] == "codecs_missing_or_empty"
    assert extra["device_id_hash"] != "private-device-id"


def test_ring_emulator_indoor_cam_capability_shape_passes_classifier() -> None:
    """Ring emulator Indoor Cam video fields satisfy the camera capability predicate."""
    assert is_ring_camera({"video": {"max_resolution": 1080, "codecs": ["AVC"]}})


def test_ring_device_collection_accepts_omitted_relationships() -> None:
    """Ring can omit JSON:API relationships that do not apply to a device."""
    base = {"type": "devices", "id": "camera-a", "attributes": {"name": "Indoor Cam"}}
    for item, expected in ((base, False), ({**base, "relationships": None}, True)):
        result = RingDeviceCollection.model_validate({"data": [item]})
        assert (result.data[0].relationships is None) is expected


def test_discovery_with_omitted_relationships_is_classified_and_counted(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Missing relationships are tolerated as absent data and reported in inventory totals."""
    caplog.set_level("INFO")

    class OmittedRelationshipsClient:
        def request_json(self, method: str, path: str) -> object:
            assert method == "GET"
            assert path == "/v1/devices?include=capabilities,status"
            return {
                "data": [
                    {
                        "type": "devices",
                        "id": "camera-without-relationships",
                        "attributes": {"name": "Indoor Cam"},
                    }
                ],
                "included": [],
            }

    raw_count, candidates = discover_camera_inventory(
        cast(RingClient, OmittedRelationshipsClient())
    )
    assert raw_count == 1
    assert candidates == ()
    classification_log = next(
        record
        for record in caplog.records
        if record.getMessage() == "ring_device_camera_classification_ambiguous"
    )
    extra = cast(dict[str, object], classification_log.__dict__)
    assert extra["failed_check"] == "capabilities_missing"
    assert "ring_device_inventory_filtered" in [record.getMessage() for record in caplog.records]


def test_discovery_rejects_malformed_relationships() -> None:
    """Malformed relationship values are invalid Ring responses, not empty objects."""

    class MalformedRelationshipsClient:
        def request_json(self, method: str, path: str) -> object:
            assert method == "GET"
            assert path == "/v1/devices?include=capabilities,status"
            return {
                "data": [
                    {
                        "type": "devices",
                        "id": "camera-a",
                        "attributes": {"name": "Indoor Cam"},
                        "relationships": "unexpected-string",
                    }
                ],
                "included": [],
            }

    with pytest.raises(SureSightError, match="invalid device inventory"):
        discover_camera_inventory(cast(RingClient, MalformedRelationshipsClient()))


def test_discovery_rejects_camera_without_location() -> None:
    """A positively classified camera without a location is an invalid Ring response."""

    class LocationlessCameraClient:
        def request_json(self, method: str, path: str) -> object:
            assert method == "GET"
            assert path == "/v1/devices?include=capabilities,status"
            return {
                "data": [
                    {
                        "type": "devices",
                        "id": "camera-a",
                        "attributes": {"name": "Indoor Cam"},
                        "relationships": {"capabilities": {"data": {"id": "caps-a"}}},
                    }
                ],
                "included": [
                    {
                        "type": "device-capabilities",
                        "id": "caps-a",
                        "attributes": {"video": {"max_resolution": 1080, "codecs": ["AVC"]}},
                    }
                ],
            }

    with pytest.raises(SureSightError, match="invalid camera resource"):
        discover_camera_inventory(cast(RingClient, LocationlessCameraClient()))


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


def test_ring_client_logs_outbound_request_without_query_string(
    caplog: pytest.LogCaptureFixture,
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """Ring API logging records method, stripped path, status, latency, and item count."""

    class FakeResponse(BytesIO):
        status = 200

        def __enter__(self) -> FakeResponse:
            return self

        def __exit__(self, *_args: object) -> None:
            self.close()

    class FakeOpener:
        def open(self, _request: object, *, timeout: float) -> FakeResponse:
            assert timeout > 0
            return FakeResponse(b'{"data":[{"id":"cam-1"},{"id":"cam-2"}]}')

    settings = RingSettings(
        oauth_client_id=SecretStr("client-id"),
        oauth_client_secret=SecretStr("client-secret"),
        appstore_hmac_key=suresight_test_keys.secret("ring-appstore-hmac"),
        webhook_signing_key=suresight_test_keys.secret("ring-webhook-signing"),
        app_name="SureSight-Test",
        app_version="0.1.0",
        hardware_id=uuid4(),
        token_encryption_keys={1: SecretStr(suresight_test_keys.base64("ring-token-encryption"))},
        current_key_version=1,
        token_endpoint_url="https://ring.example.test/oauth/token",
        api_base_url="https://ring.example.test",
    )
    client = RingClient(
        settings,
        uuid4(),
        lambda _link_id: "secret-access-token",
        opener=cast(OpenerDirector, FakeOpener()),
    )

    with caplog.at_level("INFO", logger="suresight_core.ring.client"):
        client.request_json("GET", "/v1/devices?include=capabilities&token=should-not-log")

    record = next(item for item in caplog.records if item.getMessage() == "ring_api_request")
    assert record.__dict__["method"] == "GET"
    assert record.__dict__["path"] == "/v1/devices"
    assert record.__dict__["status"] == 200
    assert isinstance(record.__dict__["latency_ms"], float)
    assert record.__dict__["item_count"] == 2
    assert "should-not-log" not in str(record.__dict__)
    assert "secret-access-token" not in str(record.__dict__)


def test_discover_camera_inventory_logs_filter_counts(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Inventory logging records raw, accepted camera, and dropped counts."""
    client = InventoryClient()
    with caplog.at_level("INFO", logger="suresight_core.ring.device_discovery"):
        raw_count, cameras = discover_camera_inventory(cast(RingClient, client))

    assert raw_count == 2
    assert len(cameras) == 1
    record = next(
        item for item in caplog.records if item.getMessage() == "ring_device_inventory_filtered"
    )
    assert record.__dict__["raw_device_count"] == 2
    assert record.__dict__["camera_count"] == 1
    assert record.__dict__["dropped_non_camera_count"] == 1
    assert isinstance(cameras, Iterable)
