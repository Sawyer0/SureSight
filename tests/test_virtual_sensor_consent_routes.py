"""Consent route tests linked to OpenSpec 4.1 and its approved scope delta."""

from __future__ import annotations

from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from services.api.routes import virtual_sensor_consent as route
from services.api.settings import Settings
from starlette.requests import Request
from starlette.types import Scope

from support_keys import SureSightTestKeys


class _Connection:
    def __init__(self, *, is_person_at_home: bool = False, accepted: bool = False) -> None:
        self.is_person_at_home = is_person_at_home
        self.accepted = accepted
        self.executions: list[tuple[str, tuple[object, ...]]] = []

    def __enter__(self) -> _Connection:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def transaction(self) -> _Connection:
        return self

    def execute(self, query: str, params: tuple[object, ...]) -> _Connection:
        self.executions.append((query, params))
        return self

    def fetchone(self) -> tuple[object, ...] | None:
        if not self.executions:
            return None
        query = self.executions[-1][0]
        if "SELECT role, is_person_at_home" in query:
            return "holder", self.is_person_at_home
        if "SELECT revoked_at IS NULL" in query:
            return (self.accepted,)
        raise AssertionError(f"Unexpected virtual-sensor consent query: {query}")


def _request(user_id: object | None) -> Request:
    scope: Scope = {
        "type": "http",
        "method": "PUT",
        "path": "/",
        "headers": [],
        "query_string": b"",
    }
    request = Request(scope)
    request.state.user_id = user_id
    return request


def _settings(keys: SureSightTestKeys) -> Settings:
    return Settings(
        database_url="postgresql://invalid",
        app_alembic_head="020_camera_consent_read_access",
        agent_internal_token=keys.secret("api-agent-internal"),
    )


def test_consent_endpoint_uses_verified_resident_identity_and_records_explicit_choice(
    monkeypatch: pytest.MonkeyPatch,
    suresight_test_keys: SureSightTestKeys,
) -> None:
    user_id, member_id, home_id = uuid4(), uuid4(), uuid4()
    connection = _Connection(is_person_at_home=True)
    decisions: list[dict[str, object]] = []

    class _Connect:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            return None

        def __enter__(self) -> _Connection:
            return connection

        def __exit__(self, *_args: object) -> None:
            return None

    def active_member(
        _conn: object, received_home: object, received_user: object
    ) -> tuple[object, str]:
        assert received_home == home_id
        assert received_user == user_id
        return member_id, "holder"

    def record(_conn: object, **kwargs: object) -> None:
        decisions.append(kwargs)

    monkeypatch.setattr(route, "connect", _Connect)
    monkeypatch.setattr(route, "active_member", active_member)
    monkeypatch.setattr(route, "record_person_at_home_consent", record)
    endpoint = route.set_consent_endpoint(_settings(suresight_test_keys))

    assert endpoint(home_id, route.VirtualSensorConsentInput(accepted=True), _request(user_id)) == {
        "accepted": True
    }
    assert decisions[0]["user_id"] == user_id
    assert decisions[0]["member_id"] == member_id
    assert decisions[0]["purpose"] == "virtual_sensors"
    assert decisions[0]["channel"] == "app"
    assert decisions[0]["accepted"] is True


def test_consent_route_rejects_caller_selected_identity_fields() -> None:
    with pytest.raises(ValidationError):
        route.VirtualSensorConsentInput.model_validate(
            {"accepted": True, "user_id": str(uuid4()), "member_id": str(uuid4())}
        )


def test_consent_route_requires_verified_session_before_database_access(
    monkeypatch: pytest.MonkeyPatch,
    suresight_test_keys: SureSightTestKeys,
) -> None:
    def reject_database(*_args: object, **_kwargs: object) -> None:
        pytest.fail("the database must not be queried without a verified session")

    monkeypatch.setattr(route, "connect", reject_database)
    request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/",
            "headers": [],
            "query_string": b"",
        }
    )
    with pytest.raises(HTTPException) as failure:
        route.set_consent_endpoint(_settings(suresight_test_keys))(
            uuid4(), route.VirtualSensorConsentInput(accepted=True), request
        )
    assert failure.value.status_code == 401


def test_consent_route_rejects_nonresident_members(
    monkeypatch: pytest.MonkeyPatch,
    suresight_test_keys: SureSightTestKeys,
) -> None:
    connection = _Connection()

    class _Connect:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            return None

        def __enter__(self) -> _Connection:
            return connection

        def __exit__(self, *_args: object) -> None:
            return None

    monkeypatch.setattr(route, "connect", _Connect)

    def holder_member(*_args: object) -> tuple[object, str]:
        return uuid4(), "holder"

    def reject_mutation(*_args: object, **_kwargs: object) -> None:
        pytest.fail("consent mutation must not run for a holder")

    monkeypatch.setattr(route, "active_member", holder_member)
    monkeypatch.setattr(route, "record_person_at_home_consent", reject_mutation)
    with pytest.raises(HTTPException) as failure:
        route.set_consent_endpoint(_settings(suresight_test_keys))(
            uuid4(), route.VirtualSensorConsentInput(accepted=True), _request(uuid4())
        )
    assert failure.value.status_code == 403


def test_consent_status_reads_only_callers_resident_record(
    monkeypatch: pytest.MonkeyPatch,
    suresight_test_keys: SureSightTestKeys,
) -> None:
    home_id, user_id, member_id = uuid4(), uuid4(), uuid4()
    connection = _Connection(accepted=True, is_person_at_home=True)
    connection.accepted = True

    class _Connect:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            return None

        def __enter__(self) -> _Connection:
            return connection

        def __exit__(self, *_args: object) -> None:
            return None

    monkeypatch.setattr(route, "connect", _Connect)

    def resident_member(*_args: object) -> tuple[object, str]:
        return member_id, "circle_member"

    monkeypatch.setattr(route, "active_member", resident_member)
    result = route.get_consent_endpoint(_settings(suresight_test_keys))(home_id, _request(user_id))
    assert result == {"accepted": True}
    assert connection.executions[1][1] == (home_id, member_id)
