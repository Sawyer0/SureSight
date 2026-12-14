"""Account-holder camera settings API behavior."""

from __future__ import annotations

from contextlib import nullcontext
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException, Request
from pydantic import ValidationError
from services.api.routes import package_watch_settings as route_module
from services.api.routes.package_watch_settings import (
    PackageCameraSettingsInput,
    package_camera_settings_endpoint,
)
from services.api.settings import Settings


class _Rows:
    def __init__(self, values: list[tuple[object, ...]]) -> None:
        self.values = values

    def fetchone(self) -> tuple[object, ...] | None:
        return self.values[0] if self.values else None


class _Connection:
    def __init__(self, member_id: UUID | None) -> None:
        self.member_id = member_id

    def __enter__(self) -> _Connection:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def transaction(self):
        return nullcontext()

    def execute(self, query: str, _params: object) -> _Rows:
        if "SELECT member.id FROM app.homes" in query:
            return _Rows([] if self.member_id is None else [(self.member_id,)])
        if "SELECT short_ref, package_watch_enabled" in query:
            return _Rows([("cam-7", False, None)])
        raise AssertionError(f"Unexpected query in package settings route test: {query}")


def _request(user_id: UUID) -> Request:
    return Request(
        {
            "type": "http",
            "method": "PATCH",
            "path": "/",
            "headers": [],
            "state": {"user_id": user_id},
        }
    )


def _settings() -> Settings:
    return Settings(database_url="postgresql://unit-test", app_alembic_head="test")


def test_account_holder_updates_camera_settings_from_verified_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Caller identity comes from the verified session (`single-holder-home-account`)."""
    home_id, device_id, user_id, member_id = uuid4(), uuid4(), uuid4(), uuid4()
    connection = _Connection(member_id)
    captured: dict[str, Any] = {}

    def connect(*_args: object, **_kwargs: object) -> _Connection:
        return connection

    monkeypatch.setattr(route_module, "connect", connect)

    def apply(_connection: object, **kwargs: object) -> None:
        captured.update(kwargs)

    monkeypatch.setattr(route_module, "apply_account_holder_camera_preferences", apply)
    result = package_camera_settings_endpoint(_settings())(
        home_id,
        device_id,
        PackageCameraSettingsInput(is_solar=True),
        _request(user_id),
    )

    assert result == {"status": "applied"}
    assert captured["actor_user_id"] == user_id
    assert captured["actor_member_id"] == member_id
    assert captured["home_id"] == home_id
    assert captured["device_id"] == device_id
    assert captured["params"] == {"is_solar": True, "device_id": "cam-7"}


def test_package_watch_can_be_enabled_with_camera_consent_without_alexa_consent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home_id, device_id, user_id, member_id = uuid4(), uuid4(), uuid4(), uuid4()
    connection = _Connection(member_id)
    captured: dict[str, Any] = {}

    def connect(*_args: object, **_kwargs: object) -> _Connection:
        return connection

    def look_in_consent(*_args: object) -> bool:
        return True

    monkeypatch.setattr(route_module, "connect", connect)
    monkeypatch.setattr(route_module, "look_in_consent_active", look_in_consent)

    def apply(_connection: object, **kwargs: object) -> None:
        captured.update(kwargs)

    monkeypatch.setattr(route_module, "apply_account_holder_camera_preferences", apply)
    result = package_camera_settings_endpoint(_settings())(
        home_id,
        device_id,
        PackageCameraSettingsInput(
            package_watch_enabled=True,
            package_crop_bbox=[0.1, 0.2, 0.8, 0.9],
        ),
        _request(user_id),
    )

    assert result == {"status": "applied"}
    assert captured["params"]["package_watch_enabled"] is True
    assert not hasattr(route_module, "virtual_sensor_consent_active")


def test_settings_reject_home_not_owned_by_verified_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection = _Connection(None)

    def connect(*_args: object, **_kwargs: object) -> _Connection:
        return connection

    monkeypatch.setattr(route_module, "connect", connect)
    with pytest.raises(HTTPException) as error:
        package_camera_settings_endpoint(_settings())(
            uuid4(),
            uuid4(),
            PackageCameraSettingsInput(is_solar=True),
            _request(uuid4()),
        )
    assert error.value.status_code == 403


def test_settings_reject_empty_and_client_supplied_identity_fields() -> None:
    endpoint = package_camera_settings_endpoint(_settings())
    with pytest.raises(HTTPException) as error:
        endpoint(uuid4(), uuid4(), PackageCameraSettingsInput(), _request(uuid4()))
    assert error.value.status_code == 422
    with pytest.raises(ValidationError):
        PackageCameraSettingsInput.model_validate(
            {"is_solar": True, "member_id": str(uuid4()), "home_id": str(uuid4())}
        )
