"""Validated Ring subscription responses and location coverage helpers."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Literal, cast

from pydantic import BaseModel, ConfigDict

from suresight_core.ring.client import RingClient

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


class SubscriptionRelationshipData(BaseModel):
    """A JSON:API relationship's data list."""

    model_config = ConfigDict(strict=True, extra="ignore")

    data: list[SubscriptionRelationship]


class SubscriptionRelationships(BaseModel):
    """Subscription coverage for devices and locations."""

    model_config = ConfigDict(strict=True, extra="ignore")

    devices: SubscriptionRelationshipData
    locations: SubscriptionRelationshipData


class RingSubscription(BaseModel):
    """One validated subscription or trial from Ring's API."""

    model_config = ConfigDict(strict=True, extra="ignore")

    type: Literal["subscriptions"]
    id: str
    attributes: SubscriptionAttributes
    relationships: SubscriptionRelationships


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
            for reference in subscription.relationships.locations.data
            if reference.type == "location"
        )

    def lapsed_location_ids(self) -> frozenset[str]:
        """Return locations whose Ring subscription is inactive."""
        return frozenset(
            reference.id
            for subscription in self.data
            if subscription.attributes.home_status == "lapsed"
            for reference in subscription.relationships.locations.data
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
                for reference in subscription.relationships.locations.data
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


def fetch_ring_subscriptions(client: RingClient) -> RingSubscriptionsResponse:
    """Read and validate Ring's authoritative current subscription snapshot."""
    response = client.request_json("GET", "/v1/accounts/me/subscriptions")
    return RingSubscriptionsResponse.model_validate(response)


def validate_subscription_payload(value: object) -> RingSubscriptionsResponse:
    """Validate an untrusted response while keeping the payload object explicit."""
    if not isinstance(value, Mapping):
        raise ValueError("Ring subscriptions response must be an object")
    return RingSubscriptionsResponse.model_validate(cast(Mapping[str, object], value))
