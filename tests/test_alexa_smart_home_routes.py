"""OpenSpec: alexa-smart-home-virtual-sensors discovery and ReportState requirements."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
from collections.abc import Mapping
from contextlib import AbstractContextManager, nullcontext
from datetime import UTC, datetime
from typing import cast
from uuid import UUID, uuid4

import pytest
import services.api.routes.alexa_smart_home as route_module
from fastapi import FastAPI, HTTPException
from fastapi.routing import APIRoute
from pydantic import SecretStr
from services.api.settings import Settings
from starlette.requests import Request
from starlette.types import Message, Scope

from support_keys import SureSightTestKeys
from suresight_core.alexa.smart_home import AlexaSmartHomeClient, LwaTokens
from suresight_core.alexa.smart_home_store import VirtualSensor
from suresight_core.ring.crypto import TokenKeyring


class _Client(AlexaSmartHomeClient):
    def __init__(self) -> None:
        pass

    def exchange_authorization_code(self, code: str) -> LwaTokens:
        assert code == "grant-code"
        return LwaTokens("event-access", "event-refresh", 3600)

    def user_profile(self, access_token: str) -> str:
        assert access_token in {"grantee-token", "scope-token"}
        return "lwa-user-1"


def _settings(keys: SureSightTestKeys) -> Settings:
    return Settings(
        database_url="postgresql://local/test",
        app_alembic_head="026_alexa_smart_home_sensors",
        alexa_smart_home_skill_id="skill-id",
        alexa_smart_home_bridge_secret=SecretStr(keys.text("alexa-bridge")),
        alexa_event_gateway_url="https://api.amazonalexa.com",
    )


def _mapping(value: object) -> Mapping[str, object]:
    assert isinstance(value, Mapping)
    return cast(Mapping[str, object], value)


def _sensor(home_id: UUID, index: int, state: str = "DETECTED") -> VirtualSensor:
    return VirtualSensor(
        id=uuid4(),
        home_id=home_id,
        device_id=None,
        sensor_kind="package_waiting",
        endpoint_id=f"suresight-{index}",
        friendly_name=f"Sensor {index}",
        current_state=state,  # type: ignore[arg-type]
        last_changed_at=datetime(2026, 12, 1, tzinfo=UTC),
        last_reported_at=None,
    )


def _directive(
    namespace: str, name: str, payload: Mapping[str, object], endpoint: object = None
) -> dict[str, object]:
    directive: dict[str, object] = {
        "header": {
            "namespace": namespace,
            "name": name,
            "messageId": "request-1",
            "payloadVersion": "3",
        },
        "payload": dict(payload),
    }
    if endpoint is not None:
        directive["endpoint"] = endpoint
    return {"directive": directive}


class _Connection:
    def __init__(self) -> None:
        self.transaction_count = 0

    def transaction(self) -> AbstractContextManager[None]:
        self.transaction_count += 1
        return nullcontext()


@pytest.mark.parametrize("signature", [None, "invalid"])
def test_bridge_authentication_fails_closed_before_directive_processing(
    signature: str | None,
    suresight_test_keys: SureSightTestKeys,
) -> None:
    app = FastAPI()
    route_module.register_alexa_smart_home_routes(app, _settings(suresight_test_keys), _Client())
    route = next(
        item
        for item in app.routes
        if isinstance(item, APIRoute) and item.path == "/alexa/smart-home"
    )

    async def receive() -> Message:
        return {"type": "http.request", "body": b"{}", "more_body": False}

    scope = cast(
        Scope,
        {
            "type": "http",
            "method": "POST",
            "path": "/alexa/smart-home",
            "headers": (
                []
                if signature is None
                else [(b"x-suresight-bridge-signature", signature.encode("ascii"))]
            ),
            "query_string": b"",
            "server": ("test", 443),
            "scheme": "https",
            "http_version": "1.1",
            "client": ("127.0.0.1", 1234),
        },
    )
    request = Request(scope, receive)
    with pytest.raises(HTTPException) as error:
        asyncio.run(route.endpoint(request))

    assert error.value.status_code == 401


def test_accept_grant_exchanges_tokens_and_stores_encrypted_link(
    monkeypatch: pytest.MonkeyPatch,
    suresight_test_keys: SureSightTestKeys,
) -> None:
    home_id = uuid4()
    stored: dict[str, object] = {}
    connection = _Connection()
    monkeypatch.setattr(
        Settings,
        "alexa_token_keyring",
        property(
            lambda _settings: TokenKeyring(
                current_version=1, keys={1: suresight_test_keys.raw("alexa-token")}
            )
        ),
    )

    def fake_connect(*_args: object, **_kwargs: object) -> object:
        return nullcontext(connection)

    def fake_link_home(_connection: object, _user: str) -> UUID:
        return home_id

    monkeypatch.setattr(route_module, "connect", fake_connect)
    monkeypatch.setattr(route_module, "link_home_for_lwa_user", fake_link_home)

    def store_tokens(_connection: object, **values: object) -> UUID:
        stored.update(values)
        return uuid4()

    monkeypatch.setattr(route_module, "store_lwa_tokens", store_tokens)
    body = _directive(
        "Alexa.Authorization",
        "AcceptGrant",
        {
            "grant": {"type": "OAuth2.AuthorizationCode", "code": "grant-code"},
            "grantee": {"type": "BearerToken", "token": "grantee-token"},
        },
    )

    response = route_module.dispatch_smart_home_directive(
        _settings(suresight_test_keys), body, _Client()
    )

    event = _mapping(response["event"])
    header = _mapping(event["header"])
    assert header["name"] == "AcceptGrant.Response"
    assert stored["home_id"] == home_id
    assert stored["lwa_user_id"] == "lwa-user-1"
    assert stored["access_token"] == "event-access"
    assert stored["refresh_token"] == "event-refresh"
    assert stored["event_gateway_url"] == "https://api.amazonalexa.com"
    assert connection.transaction_count == 1


def test_discovery_caps_endpoints_and_uses_contact_sensor_health(
    monkeypatch: pytest.MonkeyPatch,
    suresight_test_keys: SureSightTestKeys,
) -> None:
    home_id = uuid4()
    sensors = tuple(_sensor(home_id, index) for index in range(301))
    connect_options: list[dict[str, object]] = []
    connection = _Connection()

    def fake_connect(*_args: object, **kwargs: object) -> object:
        connect_options.append(kwargs)
        return nullcontext(connection)

    def fake_link_home(_connection: object, _user: str) -> UUID:
        return home_id

    def fake_true(*_args: object) -> bool:
        return True

    def fake_sensors(*_args: object) -> tuple[VirtualSensor, ...]:
        return sensors

    monkeypatch.setattr(route_module, "connect", fake_connect)
    monkeypatch.setattr(route_module, "link_home_for_lwa_user", fake_link_home)
    monkeypatch.setattr(route_module, "_active_link_exists", fake_true)
    monkeypatch.setattr(route_module, "virtual_sensor_consent_active", fake_true)
    monkeypatch.setattr(route_module, "ensure_virtual_sensors", fake_sensors)
    monkeypatch.setattr(route_module, "list_virtual_sensors", fake_sensors)
    body = _directive(
        "Alexa.Discovery",
        "Discover",
        {"scope": {"type": "BearerToken", "token": "scope-token"}},
    )

    response = route_module.dispatch_smart_home_directive(
        _settings(suresight_test_keys), body, _Client()
    )

    event = _mapping(response["event"])
    payload = _mapping(event["payload"])
    endpoints = cast(list[object], payload["endpoints"])
    assert len(endpoints) == 300
    assert connection.transaction_count == 1
    first = _mapping(endpoints[0])
    assert first["displayCategories"] == ["CONTACT_SENSOR"]
    capabilities = {
        _mapping(item)["interface"]: _mapping(item)
        for item in cast(list[object], first["capabilities"])
    }
    assert _mapping(capabilities["Alexa.ContactSensor"]["properties"]) == {
        "supported": [{"name": "detectionState"}],
        "proactivelyReported": True,
        "retrievable": True,
    }
    assert _mapping(capabilities["Alexa.EndpointHealth"]["properties"])["supported"] == [
        {"name": "connectivity"}
    ]
    assert "batteryLevel" not in str(first)
    assert connect_options == [{"autocommit": True, "prepare_threshold": None}]


def test_discovery_without_scope_token_returns_alexa_error_response(
    suresight_test_keys: SureSightTestKeys,
) -> None:
    body = _directive("Alexa.Discovery", "Discover", {"scope": {"type": "BearerToken"}})

    response = route_module.dispatch_smart_home_directive(
        _settings(suresight_test_keys), body, _Client()
    )

    event = _mapping(response["event"])
    header = _mapping(event["header"])
    payload = _mapping(event["payload"])
    assert header["name"] == "ErrorResponse"
    assert payload["type"] == "INVALID_AUTHORIZATION_CREDENTIAL"


def test_malformed_directive_returns_alexa_error_response(
    suresight_test_keys: SureSightTestKeys,
) -> None:
    response = route_module.dispatch_smart_home_directive(
        _settings(suresight_test_keys), {"directive": []}, _Client()
    )

    event = _mapping(response["event"])
    header = _mapping(event["header"])
    payload = _mapping(event["payload"])
    assert header["name"] == "ErrorResponse"
    assert payload["type"] == "INVALID_DIRECTIVE"


def test_skill_identity_comparison_uses_constant_time_function(
    monkeypatch: pytest.MonkeyPatch,
    suresight_test_keys: SureSightTestKeys,
) -> None:
    calls: list[tuple[str, str]] = []

    def compare_digest(actual: str, expected: str) -> bool:
        calls.append((actual, expected))
        return actual == expected

    monkeypatch.setattr(route_module.hmac, "compare_digest", compare_digest)
    route_module._verify_skill_id(  # pyright: ignore[reportPrivateUsage]
        _settings(suresight_test_keys),
        {"context": {"System": {"application": {"applicationId": "skill-id"}}}},
    )

    assert calls == [("skill-id", "skill-id")]


def test_malformed_json_body_returns_http_400(suresight_test_keys: SureSightTestKeys) -> None:
    settings = _settings(suresight_test_keys)
    app = FastAPI()
    route_module.register_alexa_smart_home_routes(app, settings, _Client())
    route = next(
        item
        for item in app.routes
        if isinstance(item, APIRoute) and item.path == "/alexa/smart-home"
    )
    raw_body = b"{invalid"
    bridge_secret = settings.alexa_smart_home_bridge_secret
    assert bridge_secret is not None
    signature = hmac.new(
        bridge_secret.get_secret_value().encode("utf-8"),
        raw_body,
        hashlib.sha256,
    ).hexdigest()

    async def receive() -> Message:
        return {"type": "http.request", "body": raw_body, "more_body": False}

    scope = cast(
        Scope,
        {
            "type": "http",
            "method": "POST",
            "path": "/alexa/smart-home",
            "headers": [(b"x-suresight-bridge-signature", signature.encode("ascii"))],
            "query_string": b"",
            "server": ("test", 443),
            "scheme": "https",
            "http_version": "1.1",
            "client": ("127.0.0.1", 1234),
        },
    )

    with pytest.raises(HTTPException) as error:
        asyncio.run(route.endpoint(Request(scope, receive)))

    assert error.value.status_code == 400


def test_discovery_returns_empty_when_virtual_sensor_consent_is_missing(
    monkeypatch: pytest.MonkeyPatch,
    suresight_test_keys: SureSightTestKeys,
) -> None:
    home_id = uuid4()
    connection = _Connection()

    def fake_connect(*_args: object, **_kwargs: object) -> object:
        return nullcontext(connection)

    def fake_link_home(_connection: object, _user: str) -> UUID:
        return home_id

    def fake_true(*_args: object) -> bool:
        return True

    def fake_no_consent(*_args: object) -> bool:
        return False

    monkeypatch.setattr(route_module, "connect", fake_connect)
    monkeypatch.setattr(route_module, "link_home_for_lwa_user", fake_link_home)
    monkeypatch.setattr(route_module, "_active_link_exists", fake_true)
    monkeypatch.setattr(route_module, "virtual_sensor_consent_active", fake_no_consent)
    body = _directive(
        "Alexa.Discovery",
        "Discover",
        {"scope": {"type": "BearerToken", "token": "scope-token"}},
    )

    response = route_module.dispatch_smart_home_directive(
        _settings(suresight_test_keys), body, _Client()
    )

    event = _mapping(response["event"])
    payload = _mapping(event["payload"])
    assert payload["endpoints"] == []
    assert connection.transaction_count == 1


def test_report_state_returns_detection_and_endpoint_health_ok(
    monkeypatch: pytest.MonkeyPatch,
    suresight_test_keys: SureSightTestKeys,
) -> None:
    home_id = uuid4()
    endpoint_id = "suresight-report-state"
    original = _sensor(home_id, 1, "NOT_DETECTED")
    sensor = VirtualSensor(
        original.id,
        original.home_id,
        original.device_id,
        original.sensor_kind,
        endpoint_id,
        original.friendly_name,
        original.current_state,
        original.last_changed_at,
        original.last_reported_at,
    )

    def fake_connect(*_args: object, **_kwargs: object) -> object:
        return nullcontext(object())

    def fake_link_home(_connection: object, _user: str) -> UUID:
        return home_id

    def fake_true(*_args: object) -> bool:
        return True

    def fake_sensor(*_args: object) -> VirtualSensor:
        return sensor

    monkeypatch.setattr(route_module, "connect", fake_connect)
    monkeypatch.setattr(route_module, "link_home_for_lwa_user", fake_link_home)
    monkeypatch.setattr(route_module, "_active_link_exists", fake_true)
    monkeypatch.setattr(route_module, "virtual_sensor_consent_active", fake_true)
    monkeypatch.setattr(route_module, "get_virtual_sensor", fake_sensor)
    body = _directive(
        "Alexa",
        "ReportState",
        {},
        endpoint={
            "endpointId": endpoint_id,
            "scope": {"type": "BearerToken", "token": "scope-token"},
        },
    )

    response = route_module.dispatch_smart_home_directive(
        _settings(suresight_test_keys), body, _Client()
    )

    context = _mapping(response["context"])
    properties = cast(list[object], context["properties"])
    assert _mapping(properties[0])["name"] == "detectionState"
    assert _mapping(properties[0])["value"] == "NOT_DETECTED"
    assert _mapping(properties[1])["name"] == "connectivity"
    assert _mapping(properties[1])["value"] == {"value": "OK"}
