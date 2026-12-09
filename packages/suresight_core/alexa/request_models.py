"""Validated envelope types for Alexa custom-skill requests."""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

from pydantic import BaseModel, ConfigDict


class AlexaEnvelope(BaseModel):
    """The stable Alexa request fields used by SureSight."""

    model_config = ConfigDict(extra="allow", strict=True, frozen=True)

    version: str
    request: dict[str, object]
    context: dict[str, object]

    @property
    def request_timestamp(self) -> str:
        """Return the signed request timestamp."""
        value = self.request.get("timestamp")
        if not isinstance(value, str):
            raise ValueError("Alexa request timestamp is missing")
        return value

    @property
    def request_id(self) -> str:
        """Return the Alexa request identifier for response correlation."""
        value = self.request.get("requestId")
        if not isinstance(value, str) or not value:
            raise ValueError("Alexa requestId is missing")
        return value

    @property
    def request_type(self) -> str:
        """Return a supported request type or fail validation."""
        value = self.request.get("type")
        if not isinstance(value, str):
            raise ValueError("Alexa request type is missing")
        return value

    @property
    def system_context(self) -> Mapping[str, object]:
        """Return the validated Alexa system context."""
        context = _mapping(self.context.get("System"), "context.System")
        return context

    @property
    def alexa_account_id(self) -> str:
        """Return the Alexa user ID used to resolve the linked resident."""
        user = _mapping(self.system_context.get("user"), "context.System.user")
        return _required_string(user.get("userId"), "context.System.user.userId")

    @property
    def application_id(self) -> str:
        """Return Alexa's application ID for this skill request."""
        application = _mapping(self.system_context.get("application"), "context.System.application")
        return _required_string(application.get("applicationId"), "applicationId")

    @property
    def api_access_token(self) -> str | None:
        """Return the in-session Alexa API token if one is present."""
        value = self.system_context.get("apiAccessToken")
        if value is None:
            return None
        return _required_string(value, "context.System.apiAccessToken")

    @property
    def api_endpoint(self) -> str | None:
        """Return Alexa's regional API endpoint if one is present."""
        value = self.system_context.get("apiEndpoint")
        if value is None:
            return None
        return _required_string(value, "context.System.apiEndpoint")

    @property
    def intent_name(self) -> str | None:
        """Return an intent name for intent requests."""
        if self.request_type != "IntentRequest":
            return None
        intent = _mapping(self.request.get("intent"), "request.intent")
        return _required_string(intent.get("name"), "request.intent.name")

    @property
    def intent_slots(self) -> dict[str, str]:
        """Extract string-valued intent slots after validating the Alexa shape."""
        if self.request_type != "IntentRequest":
            return {}
        intent = _mapping(self.request.get("intent"), "request.intent")
        raw_slots = intent.get("slots", {})
        slots = _mapping(raw_slots, "request.intent.slots")
        values: dict[str, str] = {}
        for name, raw_slot in slots.items():
            slot = _mapping(raw_slot, f"request.intent.slots.{name}")
            value = slot.get("value")
            if isinstance(value, str):
                values[name] = value
        return values


def _mapping(value: object, field: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping) or any(
        not isinstance(key, str) for key in cast(Mapping[object, object], value)
    ):
        raise ValueError(f"Alexa field {field} must be an object")
    return cast(Mapping[str, object], value)


def _required_string(value: object, field: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"Alexa field {field} must be a non-empty string")
    return value
