"""Authenticated Alexa Smart Home directive ingress and responses."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import UUID, uuid4

from fastapi import FastAPI, HTTPException, Request
from psycopg import Connection, connect
from services.api.settings import Settings
from starlette.concurrency import run_in_threadpool

from suresight_core.alexa.endpoints import validated_alexa_endpoint
from suresight_core.alexa.smart_home import AlexaSmartHomeClient, AlexaSmartHomeError
from suresight_core.alexa.smart_home_store import (
    VirtualSensor,
    ensure_virtual_sensors,
    get_virtual_sensor,
    link_home_for_lwa_user,
    list_virtual_sensors,
    store_lwa_tokens,
)
from suresight_core.checkins.consent import virtual_sensor_consent_active

logger = logging.getLogger(__name__)
_MAX_DIRECTIVE_BYTES = 131072
_MAX_ENDPOINTS = 300
_CONTACT_SENSOR_CAPABILITIES: list[dict[str, object]] = [
    {"type": "AlexaInterface", "interface": "Alexa", "version": "3"},
    {
        "type": "AlexaInterface",
        "interface": "Alexa.ContactSensor",
        "version": "3",
        "properties": {
            "supported": [{"name": "detectionState"}],
            "proactivelyReported": True,
            "retrievable": True,
        },
    },
    {
        "type": "AlexaInterface",
        "interface": "Alexa.EndpointHealth",
        "version": "3",
        "properties": {
            "supported": [{"name": "connectivity"}],
            "proactivelyReported": True,
            "retrievable": True,
        },
    },
]


def register_alexa_smart_home_routes(
    app: FastAPI,
    settings: Settings,
    client: AlexaSmartHomeClient | None = None,
) -> None:
    """Register the relay-only `/alexa/smart-home` directive endpoint."""
    configured_client = client or _client_from_settings(settings)

    @app.post("/alexa/smart-home")
    async def receive_smart_home_directive(request: Request) -> dict[str, object]:
        raw_body = await request.body()
        if len(raw_body) > _MAX_DIRECTIVE_BYTES:
            raise HTTPException(status_code=400, detail="Alexa directive is too large")
        verify_bridge_authentication(
            settings, raw_body, request.headers.get("X-SureSight-Bridge-Signature")
        )
        try:
            directive = json.loads(raw_body)
        except (json.JSONDecodeError, UnicodeDecodeError) as error:
            raise HTTPException(status_code=400, detail="Alexa directive is invalid") from error
        if not isinstance(directive, Mapping):
            raise HTTPException(status_code=400, detail="Alexa directive is invalid")
        return await run_in_threadpool(
            dispatch_smart_home_directive,
            settings,
            cast(Mapping[str, object], directive),
            configured_client,
        )


def dispatch_smart_home_directive(
    settings: Settings,
    directive: Mapping[str, object],
    client: AlexaSmartHomeClient | None = None,
) -> dict[str, object]:
    """Route one authenticated directive to AcceptGrant, Discover, or ReportState."""
    configured_client = client or _client_from_settings(settings)
    request_id = str(uuid4())
    try:
        body = _object(directive.get("directive"), "directive")
        header = _object(body.get("header"), "directive.header")
        namespace = _required_text(header.get("namespace"), "directive.header.namespace")
        name = _required_text(header.get("name"), "directive.header.name")
        request_id = _optional_text(header.get("messageId")) or request_id
        _verify_skill_id(settings, directive)
        if namespace == "Alexa.Authorization" and name == "AcceptGrant":
            return _process_accept_grant(settings, body, request_id, configured_client)
        if namespace == "Alexa.Discovery" and name == "Discover":
            return _process_discovery(settings, body, request_id, configured_client)
        if namespace == "Alexa" and name == "ReportState":
            return _process_report_state(settings, body, request_id, configured_client)
        return _error_response(request_id, "INVALID_DIRECTIVE", "The directive is not supported")
    except ValueError:
        return _error_response(request_id, "INVALID_DIRECTIVE", "The directive is invalid")


def _process_accept_grant(
    settings: Settings,
    directive: Mapping[str, object],
    request_id: str,
    client: AlexaSmartHomeClient,
) -> dict[str, object]:
    payload = _object(directive.get("payload"), "directive.payload")
    grant = _object(payload.get("grant"), "directive.payload.grant")
    grantee = _object(payload.get("grantee"), "directive.payload.grantee")
    code = _required_text(grant.get("code"), "directive.payload.grant.code")
    grantee_token = _required_text(grantee.get("token"), "directive.payload.grantee.token")
    api_endpoint = settings.alexa_event_gateway_url
    if api_endpoint is None:
        raise ValueError("SURESIGHT_ALEXA_EVENT_GATEWAY_URL is required")
    api_endpoint = validated_alexa_endpoint(api_endpoint)
    try:
        tokens = client.exchange_authorization_code(code)
        lwa_user_id = client.user_profile(grantee_token)
        now = datetime.now(UTC)
        with (
            connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection,
            connection.transaction(),
        ):
            home_id = link_home_for_lwa_user(connection, lwa_user_id)
            if home_id is None:
                return _error_response(
                    request_id,
                    "INVALID_AUTHORIZATION_CREDENTIAL",
                    "The Alexa account is not linked to a SureSight home",
                    namespace="Alexa.Authorization",
                )
            store_lwa_tokens(
                connection,
                home_id=home_id,
                lwa_user_id=lwa_user_id,
                access_token=tokens.access_token,
                refresh_token=tokens.refresh_token,
                expires_at=now + timedelta(seconds=tokens.expires_in),
                event_gateway_url=api_endpoint,
                now=now,
                keyring=settings.alexa_token_keyring,
            )
    except (AlexaSmartHomeError, ValueError, RuntimeError) as error:
        logger.info(
            "alexa_smart_home_accept_grant_rejected",
            extra={
                "event": "alexa_smart_home_accept_grant_rejected",
                "reason": type(error).__name__,
            },
        )
        return _error_response(
            request_id,
            "INVALID_AUTHORIZATION_CREDENTIAL",
            "The Alexa account could not be linked",
            namespace="Alexa.Authorization",
        )
    return {
        "event": {
            "header": _response_header("Alexa.Authorization", "AcceptGrant.Response", request_id),
            "payload": {},
        }
    }


def _process_discovery(
    settings: Settings,
    directive: Mapping[str, object],
    request_id: str,
    client: AlexaSmartHomeClient,
) -> dict[str, object]:
    try:
        token = _scope_token(directive)
    except ValueError:
        return _error_response(
            request_id,
            "INVALID_AUTHORIZATION_CREDENTIAL",
            "Account linking is required",
        )
    try:
        lwa_user_id = client.user_profile(token)
    except (AlexaSmartHomeError, ValueError):
        return _error_response(
            request_id,
            "INVALID_AUTHORIZATION_CREDENTIAL",
            "Account linking is required",
        )
    with (
        connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection,
        connection.transaction(),
    ):
        home_id = link_home_for_lwa_user(connection, lwa_user_id)
        if home_id is None or not _active_link_exists(connection, home_id, lwa_user_id):
            return _discovery_response(request_id, [])
        if not virtual_sensor_consent_active(connection, home_id):
            return _discovery_response(request_id, [])
        ensure_virtual_sensors(connection, home_id, datetime.now(UTC))
        sensors = list_virtual_sensors(connection, home_id)
        endpoints = [_discovery_endpoint(sensor) for sensor in sensors[:_MAX_ENDPOINTS]]
    return _discovery_response(request_id, endpoints)


def _process_report_state(
    settings: Settings,
    directive: Mapping[str, object],
    request_id: str,
    client: AlexaSmartHomeClient,
) -> dict[str, object]:
    endpoint = _object(directive.get("endpoint"), "directive.endpoint")
    endpoint_id = _required_text(endpoint.get("endpointId"), "directive.endpoint.endpointId")
    try:
        token = _scope_token(directive)
    except ValueError:
        return _error_response(
            request_id,
            "INVALID_AUTHORIZATION_CREDENTIAL",
            "Account linking is required",
        )
    try:
        lwa_user_id = client.user_profile(token)
    except (AlexaSmartHomeError, ValueError):
        return _error_response(
            request_id,
            "INVALID_AUTHORIZATION_CREDENTIAL",
            "Account linking is required",
        )
    with connect(settings.database_url, autocommit=True, prepare_threshold=None) as connection:
        home_id = link_home_for_lwa_user(connection, lwa_user_id)
        if (
            home_id is None
            or not _active_link_exists(connection, home_id, lwa_user_id)
            or not virtual_sensor_consent_active(connection, home_id)
        ):
            return _error_response(request_id, "NO_SUCH_ENDPOINT", "The endpoint is not available")
        sensor = get_virtual_sensor(connection, home_id, endpoint_id)
    if sensor is None:
        return _error_response(request_id, "NO_SUCH_ENDPOINT", "The endpoint is not available")
    now = datetime.now(UTC)
    properties = [
        _state_property(
            "Alexa.ContactSensor",
            "detectionState",
            sensor.current_state,
            sensor.last_changed_at,
        ),
        _state_property("Alexa.EndpointHealth", "connectivity", {"value": "OK"}, now),
    ]
    return {
        "event": {
            "header": _response_header(
                "Alexa", "StateReport", request_id, _correlation_token(directive)
            ),
            "endpoint": {"endpointId": endpoint_id, "cookie": {}},
            "payload": {},
        },
        "context": {"properties": properties},
    }


def verify_bridge_authentication(
    settings: Settings, body: bytes, supplied_signature: str | None
) -> None:
    secret = settings.alexa_smart_home_bridge_secret
    if secret is None or not supplied_signature:
        raise HTTPException(status_code=401, detail="Invalid bridge authentication")
    expected = hmac.new(secret.get_secret_value().encode("utf-8"), body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, supplied_signature):
        raise HTTPException(status_code=401, detail="Invalid bridge authentication")


def _verify_skill_id(settings: Settings, envelope: Mapping[str, object]) -> None:
    if settings.alexa_smart_home_skill_id is None:
        raise HTTPException(status_code=503, detail="Alexa Smart Home skill ID is not configured")
    context = envelope.get("context")
    if not isinstance(context, Mapping):
        return
    context_fields = cast(Mapping[str, object], context)
    system = context_fields.get("System")
    if not isinstance(system, Mapping):
        return
    system_fields = cast(Mapping[str, object], system)
    application = system_fields.get("application")
    if not isinstance(application, Mapping):
        return
    application_fields = cast(Mapping[str, object], application)
    application_id = application_fields.get("applicationId")
    if application_id is not None and (
        not isinstance(application_id, str)
        or not hmac.compare_digest(application_id, settings.alexa_smart_home_skill_id)
    ):
        raise HTTPException(status_code=401, detail="Invalid Alexa skill identity")


def _client_from_settings(settings: Settings) -> AlexaSmartHomeClient:
    if settings.alexa_lwa_client_id is None or settings.alexa_lwa_client_secret is None:
        raise ValueError("Alexa LWA client credentials are required for Smart Home")
    return AlexaSmartHomeClient(
        settings.alexa_lwa_client_id.get_secret_value(),
        settings.alexa_lwa_client_secret.get_secret_value(),
    )


def _discovery_endpoint(sensor: VirtualSensor) -> dict[str, object]:
    return {
        "endpointId": sensor.endpoint_id,
        "manufacturerName": "SureSight",
        "friendlyName": sensor.friendly_name,
        "description": "SureSight virtual contact sensor",
        "displayCategories": ["CONTACT_SENSOR"],
        "cookie": {},
        "capabilities": [dict(item) for item in _CONTACT_SENSOR_CAPABILITIES],
    }


def _discovery_response(request_id: str, endpoints: list[dict[str, object]]) -> dict[str, object]:
    return {
        "event": {
            "header": _response_header("Alexa.Discovery", "Discover.Response", request_id),
            "payload": {"endpoints": endpoints},
        }
    }


def _state_property(
    namespace: str, name: str, value: object, sample_time: datetime
) -> dict[str, object]:
    return {
        "namespace": namespace,
        "name": name,
        "value": value,
        "timeOfSample": sample_time.astimezone(UTC)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z"),
        "uncertaintyInMilliseconds": 0,
    }


def _scope_token(directive: Mapping[str, object]) -> str:
    payload = directive.get("payload")
    if isinstance(payload, Mapping):
        payload_fields = cast(Mapping[str, object], payload)
        scope = payload_fields.get("scope")
        if isinstance(scope, Mapping):
            scope_fields = cast(Mapping[str, object], scope)
            if isinstance(scope_fields.get("token"), str):
                return _required_text(scope_fields.get("token"), "directive.payload.scope.token")
    endpoint = directive.get("endpoint")
    if isinstance(endpoint, Mapping):
        endpoint_fields = cast(Mapping[str, object], endpoint)
        scope = endpoint_fields.get("scope")
        if isinstance(scope, Mapping):
            scope_fields = cast(Mapping[str, object], scope)
            if isinstance(scope_fields.get("token"), str):
                return _required_text(scope_fields.get("token"), "directive.endpoint.scope.token")
    raise ValueError("Alexa account-linking token is missing")


def _active_link_exists(
    connection: Connection[tuple[object, ...]], home_id: UUID, lwa_user_id: str
) -> bool:
    row = connection.execute(
        """SELECT 1 FROM app.alexa_smart_home_links
           WHERE home_id = %s AND lwa_user_id = %s AND status = 'active'""",
        (home_id, lwa_user_id),
    ).fetchone()
    return row is not None


def _error_response(
    request_id: str,
    error_type: str,
    message: str,
    *,
    namespace: str = "Alexa",
) -> dict[str, object]:
    return {
        "event": {
            "header": _response_header(namespace, "ErrorResponse", request_id),
            "payload": {"type": error_type, "message": message},
        }
    }


def _response_header(
    namespace: str,
    name: str,
    request_id: str,
    correlation_token: str | None = None,
) -> dict[str, str]:
    header = {
        "namespace": namespace,
        "name": name,
        "payloadVersion": "3",
        "messageId": f"{request_id}-{uuid4()}",
    }
    if correlation_token is not None:
        header["correlationToken"] = correlation_token
    return header


def _object(value: object, field: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise ValueError(f"Alexa field {field} must be an object")
    return cast(Mapping[str, object], value)


def _required_text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"Alexa field {field} must be a non-empty string")
    return value


def _optional_text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _correlation_token(directive: Mapping[str, object]) -> str | None:
    header = directive.get("header")
    if not isinstance(header, Mapping):
        return None
    header_fields = cast(Mapping[str, object], header)
    value = header_fields.get("correlationToken")
    return value if isinstance(value, str) and value else None
