"""Tests for Stage 4 task 1.1 Ring subscription response handling."""

from __future__ import annotations

import json
from typing import cast

import pytest
from pydantic import ValidationError

from ring_sandbox import RingVerificationTag, ring_behavior_suite
from suresight_core.billing.subscriptions import (
    RingSubscriptionsResponse,
    entitlement_allows_paid_features,
    fetch_ring_subscriptions,
    subscription_allows_paid_features,
    validate_subscription_payload,
)
from suresight_core.ring.client import RingClient
from suresight_core.ring.device_discovery import RingCameraCandidate

pytestmark = ring_behavior_suite(RingVerificationTag.ASSUMED)


def test_planless_ring_emulator_camera_remains_uncovered() -> None:
    """OpenSpec ring-device-coverage-and-billing: missing coverage denies camera actions."""
    camera = RingCameraCandidate(
        ring_device_id="stickup_cam_mini_v3", location_id="emulator-home", name="Indoor Cam"
    )
    subscriptions = RingSubscriptionsResponse(data=[])

    assert subscriptions.covered_camera_ids((camera,)) == frozenset()


def test_subscription_relationship_scopes_may_be_omitted() -> None:
    """Ring device and location scopes are independently optional in JSON:API."""
    camera = RingCameraCandidate(ring_device_id="camera-a", location_id="home-a", name="Indoor Cam")

    def snapshot(relationships: object) -> RingSubscriptionsResponse:
        return RingSubscriptionsResponse.model_validate(
            {
                "data": [
                    {
                        "type": "subscriptions",
                        "id": "subscription-a",
                        "attributes": {"sub_type": "paid", "status": "active", "plan_id": None},
                        "relationships": relationships,
                    }
                ]
            }
        )

    assert snapshot(
        {"devices": {"data": [{"type": "device", "id": "camera-a"}]}}
    ).covered_camera_ids((camera,)) == frozenset({"camera-a"})
    assert snapshot(
        {"locations": {"data": [{"type": "location", "id": "home-a"}]}}
    ).covered_camera_ids((camera,)) == frozenset({"camera-a"})
    assert snapshot({}).covered_camera_ids((camera,)) == frozenset()
    assert snapshot(None).covered_camera_ids((camera,)) == frozenset()
    assert (
        snapshot({"devices": None, "locations": None}).covered_camera_ids((camera,)) == frozenset()
    )
    assert (
        snapshot({"devices": {"data": None}, "locations": {"data": None}}).covered_camera_ids(
            (camera,)
        )
        == frozenset()
    )


def test_stage4_task_1_1_reads_location_scoped_paid_and_trial_subscriptions() -> None:
    """Stage 4 task 1.1: reconcile Ring's plural locations relationship."""
    result = RingSubscriptionsResponse.model_validate(
        {
            "data": [
                {
                    "type": "subscriptions",
                    "id": "paid-subscription",
                    "attributes": {
                        "sub_type": "paid",
                        "status": "active",
                        "plan_id": "plan-id",
                    },
                    "relationships": {
                        "devices": {"data": []},
                        "locations": {"data": [{"type": "location", "id": "location-a"}]},
                    },
                },
                {
                    "type": "subscriptions",
                    "id": "trial-subscription",
                    "attributes": {"sub_type": "trial", "status": "active", "plan_id": None},
                    "relationships": {
                        "devices": {"data": []},
                        "locations": {"data": [{"type": "location", "id": "location-b"}]},
                    },
                },
                {
                    "type": "subscriptions",
                    "id": "inactive-subscription",
                    "attributes": {
                        "sub_type": "paid",
                        "status": "inactive",
                        "plan_id": "plan-id",
                    },
                    "relationships": {
                        "devices": {"data": []},
                        "locations": {"data": [{"type": "location", "id": "location-c"}]},
                    },
                },
            ]
        }
    )

    assert result.active_location_ids() == frozenset({"location-a", "location-b"})
    assert result.lapsed_location_ids() == frozenset({"location-c"})
    assert result.data[2].attributes.home_status == "lapsed"
    assert result.home_status_for_location("location-a") == "active"
    assert result.home_status_for_location("location-b") == "trialing"
    assert result.home_status_for_location("location-c") == "lapsed"
    assert result.home_status_for_location("location-missing") == "lapsed"


def test_stage4_task_1_1_accepts_empty_snapshot_and_rejects_unknown_status() -> None:
    """Stage 4 task 1.1: empty is explicit and unsupported state fails loudly."""
    assert validate_subscription_payload({"data": []}).active_location_ids() == frozenset()
    with pytest.raises(ValidationError):
        unknown_status = json.loads(
            '{"data":[{"type":"subscriptions","id":"subscription",'
            '"attributes":{"sub_type":"paid","status":"past_due",'
            '"plan_id":"plan-id"},"relationships":{"devices":{"data":[]},'
            '"locations":{"data":[]}}}]}'
        )
        validate_subscription_payload(unknown_status)


def test_stage4_task_1_1_fetches_authoritative_ring_subscription_snapshot() -> None:
    """Stage 4 task 1.1: webhook reconciliation reads the subscriptions endpoint."""

    class MockRingClient:
        def __init__(self) -> None:
            self.request: tuple[str, str, object | None] | None = None

        def request_json(self, method: str, path: str, *, payload: object | None = None) -> object:
            self.request = method, path, payload
            return {"data": []}

    client = MockRingClient()
    response = fetch_ring_subscriptions(cast(RingClient, client))

    assert response.active_location_ids() == frozenset()
    assert client.request == ("GET", "/v1/accounts/me/subscriptions", None)


def test_stage4_task_1_2_paid_feature_status_helper_fails_closed() -> None:
    """Stage 4 task 1.2: lapsed and canceled do not permit paid features."""
    assert subscription_allows_paid_features("trialing")
    assert subscription_allows_paid_features("active")
    assert not subscription_allows_paid_features("lapsed")
    assert not subscription_allows_paid_features("canceled")
    with pytest.raises(ValueError, match="not recognized"):
        subscription_allows_paid_features("unknown")


def test_stage4_task_1_2_staging_override_is_rejected_in_production() -> None:
    """Stage 4 task 1.2: only a non-production app can apply a staging override."""
    assert entitlement_allows_paid_features("canceled", app_env="staging", staging_override=True)
    with pytest.raises(ValueError, match="forbidden in production"):
        entitlement_allows_paid_features("active", app_env="production", staging_override=True)
    with pytest.raises(ValueError, match="forbidden in production"):
        entitlement_allows_paid_features("active", app_env=" Production ", staging_override=True)
    assert not entitlement_allows_paid_features(
        "canceled", app_env="production", staging_override=False
    )
