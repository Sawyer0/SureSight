"""Stateless relay for Alexa Smart Home directives to the SureSight API."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import cast
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

_SMART_HOME_PATH = "/alexa/smart-home"
_SUPPORTED_DIRECTIVES = frozenset(
    {
        ("Alexa.Authorization", "AcceptGrant"),
        ("Alexa.Discovery", "Discover"),
        ("Alexa", "ReportState"),
    }
)
_MAX_RESPONSE_BYTES = 1_048_576


class RelayRequestError(ValueError):
    """Raised when a Smart Home directive cannot be safely forwarded."""


@dataclass(frozen=True, slots=True)
class RelaySettings:
    """Configuration required by the stateless Lambda relay."""

    api_base_url: str
    skill_id: str
    bridge_secret: str

    def __post_init__(self) -> None:
        parsed = urlsplit(self.api_base_url)
        if (
            parsed.scheme != "https"
            or parsed.hostname is None
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("The Alexa Smart Home API base URL must be an HTTPS origin")
        if not self.skill_id:
            raise ValueError("The Alexa Smart Home skill ID is required")
        if not self.bridge_secret:
            raise ValueError("The Alexa Smart Home bridge secret is required")


RelayTransport = Callable[[str, bytes, Mapping[str, str]], tuple[int, bytes]]


def lambda_function(event: object, context: object) -> dict[str, object]:
    """Validate one Alexa directive and relay it with bridge authentication.

    Configure the Alexa Skills Kit Lambda trigger with the same skill ID as
    ``SURESIGHT_ALEXA_SMART_HOME_SKILL_ID``. The event is also checked for its
    application ID before any request is sent to the API.
    """
    del context
    settings = RelaySettings(
        api_base_url=_required_environment("SURESIGHT_API_BASE_URL"),
        skill_id=_required_environment("SURESIGHT_ALEXA_SMART_HOME_SKILL_ID"),
        bridge_secret=_required_environment("SURESIGHT_ALEXA_SMART_HOME_BRIDGE_SECRET"),
    )
    return relay_directive(event, settings, _post_api_request)


def relay_directive(
    event: object,
    settings: RelaySettings,
    transport: RelayTransport,
) -> dict[str, object]:
    """Forward one allowlisted directive and return the API JSON response."""
    if not _has_string_keys(event):
        raise RelayRequestError("Alexa Smart Home event must be a JSON object")
    event_fields = cast(Mapping[str, object], event)
    directive = _mapping(event_fields.get("directive"), "directive")
    header = _mapping(directive.get("header"), "directive.header")
    namespace = _required_text(header.get("namespace"), "directive.header.namespace")
    name = _required_text(header.get("name"), "directive.header.name")
    if (namespace, name) not in _SUPPORTED_DIRECTIVES:
        raise RelayRequestError("Alexa Smart Home directive is not supported by the relay")
    application_id = _application_id(event_fields)
    if application_id is not None and not hmac.compare_digest(application_id, settings.skill_id):
        raise RelayRequestError("Alexa Smart Home skill ID does not match the configured skill")

    body = json.dumps(event, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    signature = hmac.new(settings.bridge_secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    api_url = settings.api_base_url + _SMART_HOME_PATH
    _status, response_body = transport(
        api_url,
        body,
        {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "X-SureSight-Bridge-Signature": signature,
        },
    )
    try:
        response_value = json.loads(response_body)
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise RelayRequestError("SureSight Smart Home API returned invalid JSON") from error
    if not _has_string_keys(response_value):
        raise RelayRequestError("SureSight Smart Home API response must be a JSON object")
    return dict(cast(Mapping[str, object], response_value))


def _application_id(event: Mapping[str, object]) -> str | None:
    """Read an optional skill application ID if the event includes one."""
    context = event.get("context")
    if _has_string_keys(context):
        context_fields = cast(Mapping[str, object], context)
        system = context_fields.get("System")
        if _has_string_keys(system):
            system_fields = cast(Mapping[str, object], system)
            application = system_fields.get("application")
            if _has_string_keys(application):
                application_fields = cast(Mapping[str, object], application)
                if "applicationId" in application_fields:
                    return _validated_application_id(application_fields["applicationId"])
    if "applicationId" in event:
        return _validated_application_id(event["applicationId"])
    return None


def _validated_application_id(value: object) -> str:
    """Reject malformed application IDs instead of treating them as absent."""
    if not isinstance(value, str) or not value:
        raise RelayRequestError("Alexa Smart Home event has an invalid skill application ID")
    return value


def _required_environment(name: str) -> str:
    value = os.environ.get(name)
    if value is None or not value.strip():
        raise RuntimeError(f"Required Lambda setting {name} is missing")
    return value.strip()


def _mapping(value: object, field_name: str) -> Mapping[str, object]:
    if not _has_string_keys(value):
        raise RelayRequestError(f"Alexa Smart Home event is missing {field_name}")
    return cast(Mapping[str, object], value)


def _has_string_keys(value: object) -> bool:
    """Check that a JSON object mapping contains only string keys."""
    if not isinstance(value, Mapping):
        return False
    typed_mapping = cast(Mapping[object, object], value)
    return all(isinstance(key, str) for key in typed_mapping)


def _required_text(value: object, field_name: str) -> str:
    if not isinstance(value, str) or not value:
        raise RelayRequestError(f"Alexa Smart Home event is missing {field_name}")
    return value


def _post_api_request(
    url: str,
    body: bytes,
    headers: Mapping[str, str],
) -> tuple[int, bytes]:
    request = Request(url, data=body, headers=dict(headers), method="POST")
    try:
        with urlopen(request, timeout=2.5) as response:
            return response.status, response.read(_MAX_RESPONSE_BYTES)
    except HTTPError as error:
        return error.code, error.read(_MAX_RESPONSE_BYTES)
    except (URLError, TimeoutError) as error:
        raise RelayRequestError("SureSight Smart Home API request failed") from error
