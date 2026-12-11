"""OpenSpec requirement: alexa-smart-home-virtual-sensors.

See openspec/changes/alexa-virtual-sensors/specs/alexa-smart-home-virtual-sensors/spec.md.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Mapping
from typing import cast

import pytest
from infra.alexa_smart_home_relay.lambda_function import (
    RelayRequestError,
    RelaySettings,
    relay_directive,
)


def test_relay_forwards_supported_directive_with_body_hmac() -> None:
    """A configured-skill Discover directive is sent with an HMAC of its exact body."""
    event = _event("Alexa.Discovery", "Discover")
    captured: dict[str, object] = {}

    def transport(url: str, body: bytes, headers: Mapping[str, str]) -> tuple[int, bytes]:
        captured.update(url=url, body=body, headers=headers)
        return 200, b'{"event":{"header":{"name":"Discover.Response"}}}'

    result = relay_directive(event, _settings(), transport)
    assert result == {"event": {"header": {"name": "Discover.Response"}}}
    assert captured["url"] == "https://api.example.test/alexa/smart-home"
    assert captured["body"] == json.dumps(event, ensure_ascii=False, separators=(",", ":")).encode(
        "utf-8"
    )
    sent_body = captured["body"]
    sent_headers = cast(Mapping[str, str], captured["headers"])
    assert isinstance(sent_body, bytes)
    expected = hmac.new(b"bridge-secret", sent_body, hashlib.sha256).hexdigest()
    assert sent_headers["X-SureSight-Bridge-Signature"] == expected


@pytest.mark.parametrize(
    ("namespace", "name"),
    [("Alexa.Authorization", "AcceptGrant"), ("Alexa", "ReportState")],
)
def test_relay_forwards_only_supported_alexa_directive_pairs(namespace: str, name: str) -> None:
    """AcceptGrant and ReportState use the same stateless relay contract."""
    event = _event(namespace, name)
    responses: list[bytes] = []

    def transport(_url: str, _body: bytes, _headers: Mapping[str, str]) -> tuple[int, bytes]:
        responses.append(b"called")
        return 200, b'{"ok":true}'

    assert relay_directive(event, _settings(), transport) == {"ok": True}
    assert responses == [b"called"]


def test_relay_accepts_standard_event_without_id_but_rejects_mismatched_id() -> None:
    """AWS trigger locks the skill when standard directives omit their application ID."""
    calls = 0

    def transport(_url: str, _body: bytes, _headers: Mapping[str, str]) -> tuple[int, bytes]:
        nonlocal calls
        calls += 1
        return 200, b"{}"

    missing = _event("Alexa.Discovery", "Discover")
    del missing["context"]
    assert relay_directive(missing, _settings(), transport) == {}

    mismatched = _event("Alexa.Discovery", "Discover", application_id="different-skill")
    with pytest.raises(RelayRequestError, match="does not match"):
        relay_directive(mismatched, _settings(), transport)
    assert calls == 1


def test_relay_rejects_unsupported_directive_before_forwarding() -> None:
    """The relay does not forward control or unrecognized directive namespaces."""
    calls = 0

    def transport(_url: str, _body: bytes, _headers: Mapping[str, str]) -> tuple[int, bytes]:
        nonlocal calls
        calls += 1
        return 200, b"{}"

    with pytest.raises(RelayRequestError, match="not supported"):
        relay_directive(_event("Alexa.PowerController", "TurnOn"), _settings(), transport)
    assert calls == 0


def test_relay_returns_api_error_json_without_rewriting_it() -> None:
    """A FastAPI JSON error body is passed through without status translation."""
    response_body = b'{"type":"Alexa.ErrorResponse","payload":{"type":"INTERNAL_ERROR"}}'

    def transport(_url: str, _body: bytes, _headers: Mapping[str, str]) -> tuple[int, bytes]:
        return 401, response_body

    assert relay_directive(
        _event("Alexa.Discovery", "Discover"), _settings(), transport
    ) == json.loads(response_body)


def _settings() -> RelaySettings:
    return RelaySettings(
        api_base_url="https://api.example.test",
        skill_id="configured-skill",
        bridge_secret="bridge-secret",
    )


def _event(
    namespace: str, name: str, application_id: str = "configured-skill"
) -> dict[str, object]:
    return {
        "context": {"System": {"application": {"applicationId": application_id}}},
        "directive": {
            "header": {"namespace": namespace, "name": name, "payloadVersion": "3"},
            "payload": {},
        },
    }
