from __future__ import annotations

import pytest

from ring_sandbox import RingVerificationTag, ring_behavior_suite
from whep_playground_smoke import first_ring_device_id

pytestmark = ring_behavior_suite(RingVerificationTag.ASSUMED)


def test_smoke_device_id_comes_from_ring_inventory() -> None:
    """Assumed: validate the shape and selection of Ring inventory responses."""
    ring_device_id = "ava1.ring.device.id-returned-by-ring"
    payload = {
        "data": [
            {
                "type": "devices",
                "id": ring_device_id,
                "attributes": {"name": "Playground Device"},
                "relationships": {"location": {"data": {"id": "location-id"}}},
            }
        ]
    }

    assert first_ring_device_id(payload) == ring_device_id


def test_smoke_device_selection_fails_for_empty_ring_inventory() -> None:
    """Assumed: an empty Ring inventory cannot provide a WHEP device ID."""
    with pytest.raises(ValueError, match="Ring returned no devices"):
        first_ring_device_id({"data": []})


def test_smoke_device_selection_rejects_invalid_ring_inventory() -> None:
    """Assumed: malformed Ring inventory is rejected before WHEP setup."""
    with pytest.raises(ValueError, match="invalid device inventory"):
        first_ring_device_id({"data": [{"id": "unvalidated-id"}]})
