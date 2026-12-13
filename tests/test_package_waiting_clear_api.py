"""Tests link to the account-holder Package Waiting clear decision in the pivot task tracker."""

from __future__ import annotations

from contextlib import nullcontext
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.routing import APIRoute
from services.api.routes import package_watch_settings as route_module
from services.api.routes.package_watch_settings import (
    clear_package_waiting_endpoint,
    register_package_camera_settings_routes,
)
from services.api.settings import Settings


class _Rows:
    def __init__(self, values: list[tuple[object, ...]]) -> None:
        self.values = values

    def fetchall(self) -> list[tuple[object, ...]]:
        return self.values

    def fetchone(self) -> tuple[object, ...] | None:
        return self.values[0] if self.values else None


class _Connection:
    def __init__(self, cleared_ids: list[tuple[object, ...]]) -> None:
        self.cleared_ids = cleared_ids
        self.statements: list[tuple[str, object]] = []

    def __enter__(self) -> _Connection:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def transaction(self):
        return nullcontext()

    def execute(self, query: str, params: object) -> _Rows:
        self.statements.append((query, params))
        if "UPDATE app.devices" in query:
            return _Rows(self.cleared_ids)
        if "SELECT EXISTS" in query:
            return _Rows([(False,)])
        raise AssertionError(f"Unexpected package clear query: {query}")


def _request(user_id: UUID) -> Request:
    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/",
            "headers": [],
            "state": {"user_id": user_id},
        }
    )


def _settings() -> Settings:
    return Settings(database_url="postgresql://unit-test", app_alembic_head="test")


def test_verified_holder_clears_all_active_package_cameras_and_rollup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Holder clear invalidates the current incident and closes the Alexa home sensor."""
    home_id, user_id, member_id = uuid4(), uuid4(), uuid4()
    camera_ids = [uuid4(), uuid4()]
    connection = _Connection([(camera_ids[0],), (camera_ids[1],)])
    captured: dict[str, Any] = {}

    def fake_connect(*_args: object, **_kwargs: object) -> _Connection:
        return connection

    monkeypatch.setattr(route_module, "connect", fake_connect)

    def require_holder(_connection: object, target_home: UUID, actor_user: UUID) -> UUID:
        captured["holder_check"] = (target_home, actor_user)
        return member_id

    def update_sensor(_connection: object, **kwargs: object) -> bool:
        captured["sensor_update"] = kwargs
        return True

    monkeypatch.setattr(route_module, "account_holder_member_id", require_holder)
    monkeypatch.setattr(route_module, "update_virtual_sensor", update_sensor)
    resolved: list[dict[str, object]] = []

    def resolve_alert(_connection: object, **kwargs: object) -> UUID:
        resolved.append(kwargs)
        return uuid4()

    monkeypatch.setattr(route_module, "resolve_condition_alert", resolve_alert)
    result = clear_package_waiting_endpoint(_settings())(home_id, _request(user_id))

    assert result == {"status": "cleared", "cameras_cleared": 2}
    assert captured["holder_check"] == (home_id, user_id)
    assert captured["sensor_update"]["home_id"] == home_id
    assert captured["sensor_update"]["sensor_kind"] == "package_waiting"
    assert captured["sensor_update"]["state"] == "DETECTED"
    assert [alert["device_id"] for alert in resolved] == camera_ids
    assert all(alert["condition"] == "package_waiting" for alert in resolved)
    clear_query = connection.statements[0][0]
    assert "package_present = FALSE" in clear_query
    assert "package_incident_id = NULL" in clear_query
    assert "package_followup_pair_count = 0" in clear_query
    assert "package_watch_enabled IS TRUE" in clear_query


def test_package_clear_requires_the_verified_holder(monkeypatch: pytest.MonkeyPatch) -> None:
    connection = _Connection([])

    def fake_connect(*_args: object, **_kwargs: object) -> _Connection:
        return connection

    monkeypatch.setattr(route_module, "connect", fake_connect)

    def reject_holder(*_args: object) -> UUID:
        raise HTTPException(status_code=403, detail="Account holder access is required")

    monkeypatch.setattr(route_module, "account_holder_member_id", reject_holder)
    with pytest.raises(HTTPException) as error:
        clear_package_waiting_endpoint(_settings())(uuid4(), _request(uuid4()))
    assert error.value.status_code == 403
    assert connection.statements == []


def test_package_clear_without_active_incidents_is_idempotent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection = _Connection([])

    def fake_connect(*_args: object, **_kwargs: object) -> _Connection:
        return connection

    def allow_holder(*_args: object) -> UUID:
        return uuid4()

    def fail_on_sensor_update(*_args: object, **_kwargs: object) -> bool:
        pytest.fail("No rollup update expected without active state")

    monkeypatch.setattr(route_module, "connect", fake_connect)
    monkeypatch.setattr(route_module, "account_holder_member_id", allow_holder)
    monkeypatch.setattr(
        route_module,
        "update_virtual_sensor",
        fail_on_sensor_update,
    )

    result = clear_package_waiting_endpoint(_settings())(uuid4(), _request(uuid4()))

    assert result == {"status": "unchanged", "cameras_cleared": 0}
    assert len(connection.statements) == 1


def test_package_clear_endpoint_is_registered_for_signed_in_home() -> None:
    app = FastAPI()
    register_package_camera_settings_routes(app, _settings())
    assert any(
        isinstance(route, APIRoute)
        and route.path == "/homes/{home_id}/package-watch/clear"
        and "POST" in (route.methods or set())
        for route in app.routes
    )
