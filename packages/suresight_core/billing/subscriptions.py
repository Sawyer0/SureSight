"""Validated Ring subscription responses and location coverage helpers."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Literal, cast

from pydantic import BaseModel, ConfigDict, Field

from suresight_core.ring.client import RingClient
from suresight_core.ring.device_discovery import RingCameraCandidate

_HOME_SUBSCRIPTION_STATUSES = frozenset({"trialing", "active", "lapsed", "canceled"})


def subscription_allows_paid_features(status: str) -> bool:
    """Return whether a known home subscription state permits paid features."""
    if status not in _HOME_SUBSCRIPTION_STATUSES:
        raise ValueError("Home subscription status is not recognized")
    return status in {"trialing", "active"}


def entitlement_allows_paid_features(status: str, *, app_env: str, staging_override: bool) -> bool:
    """Apply a non-production staging override before checking home state."""
    normalized_environment = app_env.strip().lower()
    if not normalized_environment:
        raise ValueError("Application environment is required for entitlement checks")
    if staging_override:
        if normalized_environment == "production":
            raise ValueError("Staging entitlement override is forbidden in production")
        if status not in _HOME_SUBSCRIPTION_STATUSES:
            raise ValueError("Home subscription status is not recognized")
        return True
    return subscription_allows_paid_features(status)


class SubscriptionAttributes(BaseModel):
    """Ring subscription state without inferring reasons for deactivation."""

    model_config = ConfigDict(strict=True, extra="ignore")

    sub_type: Literal["paid", "trial"]
    status: Literal["active", "inactive"]
    plan_id: str | None

    @property
    def home_status(self) -> Literal["active", "lapsed"]:
        """Map Ring's inactive state to the approved fail-closed home state."""
        return "active" if self.status == "active" else "lapsed"


class SubscriptionRelationship(BaseModel):
    """One resource reference in a subscription relationship."""

    model_config = ConfigDict(strict=True, extra="ignore")

    type: str
    id: str


def _empty_relationship_references() -> list[SubscriptionRelationship]:
    """Return an independent empty relationship list for omitted Ring scopes."""
    return []


class SubscriptionRelationshipData(BaseModel):
    """A JSON:API relationship's data list."""

    model_config = ConfigDict(strict=True, extra="ignore")

    data: list[SubscriptionRelationship] | None = Field(
        default_factory=_empty_relationship_references
    )


class SubscriptionRelationships(BaseModel):
    """Subscription coverage for devices and locations."""

    model_config = ConfigDict(strict=True, extra="ignore")

    devices: SubscriptionRelationshipData | None = Field(
        default_factory=SubscriptionRelationshipData
    )
    locations: SubscriptionRelationshipData | None = Field(
        default_factory=SubscriptionRelationshipData
    )

    @property
    def device_references(self) -> list[SubscriptionRelationship]:
        """Return device references, treating an omitted/null scope as empty."""
        return [] if self.devices is None or self.devices.data is None else self.devices.data

    @property
    def location_references(self) -> list[SubscriptionRelationship]:
        """Return location references, treating an omitted/null scope as empty."""
        return [] if self.locations is None or self.locations.data is None else self.locations.data


class RingSubscription(BaseModel):
    """One validated subscription or trial from Ring's API."""

    model_config = ConfigDict(strict=True, extra="ignore")

    type: Literal["subscriptions"]
    id: str
    attributes: SubscriptionAttributes
    relationships: SubscriptionRelationships | None = Field(
        default_factory=SubscriptionRelationships
    )

    @property
    def scopes(self) -> SubscriptionRelationships:
        """Return the subscription scopes, treating null relationships as empty."""
        return self.relationships if self.relationships is not None else SubscriptionRelationships()


class RingSubscriptionsResponse(BaseModel):
    """Validated envelope returned by GET /v1/accounts/me/subscriptions."""

    model_config = ConfigDict(strict=True, extra="ignore")

    data: list[RingSubscription]

    def active_location_ids(self) -> frozenset[str]:
        """Return IDs with an active location-scoped paid plan or trial."""
        return frozenset(
            reference.id
            for subscription in self.data
            if subscription.attributes.status == "active"
            for reference in subscription.scopes.location_references
            if reference.type == "location"
        )

    def covered_camera_ids(self, cameras: Iterable[RingCameraCandidate]) -> frozenset[str]:
        """Return camera IDs covered by the union of active device/location plans."""
        active_devices = {
            reference.id
            for subscription in self.data
            if subscription.attributes.status == "active"
            for reference in subscription.scopes.device_references
            if reference.type in {"device", "devices"}
        }
        active_locations = self.active_location_ids()
        return frozenset(
            camera.ring_device_id
            for camera in cameras
            if camera.location_id in active_locations or camera.ring_device_id in active_devices
        )

    def lapsed_location_ids(self) -> frozenset[str]:
        """Return locations whose Ring subscription is inactive."""
        return frozenset(
            reference.id
            for subscription in self.data
            if subscription.attributes.home_status == "lapsed"
            for reference in subscription.scopes.location_references
            if reference.type == "location"
        )

    def home_status_for_location(self, location_id: str) -> Literal["trialing", "active", "lapsed"]:
        """Resolve one linked Ring location from the authoritative snapshot.

        Paid coverage takes precedence if a Ring account returns overlapping
        active trial and paid resources. Ring's inactive status maps to the
        user-approved fail-closed ``lapsed`` state. A missing location is also
        lapsed because the snapshot is authoritative for current coverage.
        """
        matching = [
            subscription
            for subscription in self.data
            if any(
                reference.type == "location" and reference.id == location_id
                for reference in subscription.scopes.location_references
            )
        ]
        active = [
            subscription for subscription in matching if subscription.attributes.status == "active"
        ]
        if any(subscription.attributes.sub_type == "paid" for subscription in active):
            return "active"
        if active:
            return "trialing"
        return "lapsed"

    def status_for_device(
        self, device_id: str, location_id: str, source_updated_at: datetime
    ) -> tuple[Literal["trialing", "active", "lapsed"], datetime]:
        """Resolve direct device and containing-location subscriptions together.

        Ring can describe the same entitlement through either relationship.
        Inactive wins source-time ties, and a paid active entitlement wins an
        equal-time active trial. Cache writes compare provider source times.
        """
        candidates: list[tuple[datetime, int, int, Literal["trialing", "active", "lapsed"]]] = []
        for subscription in self.data:
            relationships = subscription.scopes
            matches_device = any(
                reference.type in {"device", "devices"} and reference.id == device_id
                for reference in relationships.device_references
            )
            matches_location = any(
                reference.type == "location" and reference.id == location_id
                for reference in relationships.location_references
            )
            if not (matches_device or matches_location):
                continue
            status = (
                subscription.attributes.home_status
                if subscription.attributes.status == "inactive"
                else ("active" if subscription.attributes.sub_type == "paid" else "trialing")
            )
            source_time = source_updated_at
            inactive_priority = int(status == "lapsed")
            paid_priority = int(status == "active")
            candidates.append((source_time, inactive_priority, paid_priority, status))
        if not candidates:
            return "lapsed", source_updated_at
        newest_source_time = max(candidate[0] for candidate in candidates)
        newest = [candidate for candidate in candidates if candidate[0] == newest_source_time]
        resolved = max(newest, key=lambda candidate: (candidate[1], candidate[2]))
        return resolved[3], resolved[0]


def fetch_ring_subscriptions(client: RingClient) -> RingSubscriptionsResponse:
    """Read and validate Ring's authoritative current subscription snapshot."""
    response = client.request_json("GET", "/v1/accounts/me/subscriptions")
    return RingSubscriptionsResponse.model_validate(response)


def validate_subscription_payload(value: object) -> RingSubscriptionsResponse:
    """Validate an untrusted response while keeping the payload object explicit."""
    if not isinstance(value, Mapping):
        raise ValueError("Ring subscriptions response must be an object")
    return RingSubscriptionsResponse.model_validate(cast(Mapping[str, object], value))
