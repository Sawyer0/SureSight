"""API boundary tests for approved package camera settings."""

from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException, Request
from pydantic import ValidationError
from services.api.routes import package_watch_settings as route_module
from services.api.routes.package_watch_settings import (
    PackageCameraSettingsInput,
    package_camera_settings_confirmation_endpoint,
)
from services.api.settings import Settings

from suresight_core.changes.validation_errors import ChangeValidationError


class _Rows:
    def __init__(self, values: list[tuple[object, ...]]) -> None:
        self.values = values

    def fetchone(self) -> tuple[object, ...] | None:
        return self.values[0] if self.values else None

    def fetchall(self) -> list[tuple[object, ...]]:
        return self.values


class _Connection:
    def __init__(self, approvers: list[tuple[object, ...]]) -> None:
        self.approvers = approvers

    def __enter__(self) -> _Connection:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def transaction(self):
        return nullcontext()

    def execute(self, query: str, params: object) -> _Rows:
        if "SELECT short_ref, package_watch_enabled" in query:
            return _Rows([("cam-7", False, None)])
        if "SELECT id, role FROM app.members" in query:
            return _Rows(self.approvers)
        if "SELECT can_look_in, is_person_at_home FROM app.members" in query:
            return _Rows([(True, False)])
        raise AssertionError("Unexpected query in settings route test")


def _request(user_id: UUID) -> Request:
    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "",
            "headers": [],
            "state": {"user_id": user_id},
        }
    )


def _settings() -> Settings:
    return Settings(database_url="postgresql://unit-test", app_alembic_head="test")


def test_settings_submission_uses_session_identity_and_separate_approver(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenSpec task 4.2 stores settings as a distinct-human pending confirmation."""
    home_id, device_id = uuid4(), uuid4()
    user_id, requester_id, approver_id = uuid4(), uuid4(), uuid4()
    connection = _Connection([(approver_id, "manager")])
    captured: dict[str, Any] = {}

    def fake_connect(*args: object, **kwargs: object) -> _Connection:
        return connection

    def fake_active_member(*args: object) -> tuple[UUID, str]:
        return requester_id, "holder"

    def fake_consent(*args: object) -> bool:
        return True

    monkeypatch.setattr(route_module, "connect", fake_connect)
    monkeypatch.setattr(route_module, "active_member", fake_active_member)
    monkeypatch.setattr(route_module, "virtual_sensor_consent_active", fake_consent)

    def create_pending(_connection: object, **kwargs: object):
        captured.update(kwargs)
        return SimpleNamespace(id=uuid4(), status="pending"), True

    monkeypatch.setattr(route_module, "create_pending_confirmation", create_pending)
    endpoint = package_camera_settings_confirmation_endpoint(_settings())
    response = endpoint(
        home_id,
        device_id,
        PackageCameraSettingsInput(
            package_watch_enabled=True,
            is_solar=True,
            package_crop_bbox=[0.05, 0.2, 0.95, 0.8],
        ),
        _request(user_id),
    )

    assert response["status"] == "pending"
    assert response["confirmation_id"]
    assert captured["approval_mode"] == "multi_party"
    assert captured["channel"] == "app"
    assert captured["required_approver_ids"] == (approver_id,)
    claims = captured["claims"]
    assert claims.user_id == user_id
    assert claims.member_id == requester_id
    assert claims.home_id == home_id
    assert claims.role == "holder"
    change = captured["changes"][0]
    assert change.kind == "set_camera_virtual_sensors"
    assert change.params == {
        "device_id": "cam-7",
        "package_watch_enabled": True,
        "is_solar": True,
        "package_crop_bbox": [0.05, 0.2, 0.95, 0.8],
    }


def test_settings_submission_requires_a_distinct_accepted_approver(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenSpec task 4.2 rejects camera settings when no other approver is available."""
    connection = _Connection([])

    def fake_connect(*args: object, **kwargs: object) -> _Connection:
        return connection

    def fake_active_member(*args: object) -> tuple[UUID, str]:
        return uuid4(), "holder"

    def unexpected_confirmation(*args: object, **kwargs: object) -> object:
        pytest.fail("A confirmation was created without an approver")

    monkeypatch.setattr(route_module, "connect", fake_connect)
    monkeypatch.setattr(route_module, "active_member", fake_active_member)
    monkeypatch.setattr(route_module, "create_pending_confirmation", unexpected_confirmation)
    endpoint = package_camera_settings_confirmation_endpoint(_settings())
    with pytest.raises(HTTPException) as error:
        endpoint(uuid4(), uuid4(), PackageCameraSettingsInput(is_solar=True), _request(uuid4()))
    assert error.value.status_code == 409


def test_settings_submission_rejects_empty_settings_before_confirmation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenSpec task 4.2 rejects device-only requests before notifying an approver."""
    connection = _Connection([(uuid4(), "manager")])

    def fake_connect(*args: object, **kwargs: object) -> _Connection:
        return connection

    def fake_active_member(*args: object) -> tuple[UUID, str]:
        return uuid4(), "holder"

    def unexpected_confirmation(*args: object, **kwargs: object) -> object:
        pytest.fail("A confirmation was created for an empty setting update")

    monkeypatch.setattr(route_module, "connect", fake_connect)
    monkeypatch.setattr(route_module, "active_member", fake_active_member)
    monkeypatch.setattr(route_module, "create_pending_confirmation", unexpected_confirmation)
    endpoint = package_camera_settings_confirmation_endpoint(_settings())
    with pytest.raises(ChangeValidationError, match="setting is required"):
        endpoint(uuid4(), uuid4(), PackageCameraSettingsInput(), _request(uuid4()))


def test_settings_body_rejects_client_supplied_identity_fields() -> None:
    """OpenSpec task 4.2 accepts only setting values from the browser."""
    with pytest.raises(ValidationError):
        PackageCameraSettingsInput.model_validate(
            {"is_solar": True, "member_id": str(uuid4()), "approver_id": str(uuid4())}
        )


def test_resident_preferences_apply_directly_without_confirmation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenSpec task 6.1 applies resident camera preferences with direct actor audit."""
    home_id, device_id = uuid4(), uuid4()
    user_id, resident_id = uuid4(), uuid4()
    connection = _Connection([])
    direct: dict[str, object] = {}

    def fake_connect(*args: object, **kwargs: object) -> _Connection:
        return connection

    def fake_member(*args: object) -> tuple[UUID, str]:
        return resident_id, "circle_member"

    def fake_consent(*args: object) -> bool:
        return True

    monkeypatch.setattr(route_module, "connect", fake_connect)
    monkeypatch.setattr(route_module, "active_member", fake_member)
    monkeypatch.setattr(route_module, "virtual_sensor_consent_active", fake_consent)

    def actor_claims(*args: object, **kwargs: object):
        return SimpleNamespace(is_person_at_home=True)

    def direct_apply(_connection: object, **kwargs: object) -> None:
        direct.update(kwargs)

    def unexpected_confirmation(*args: object, **kwargs: object) -> object:
        pytest.fail("Resident preferences must not create a self-approved confirmation")

    monkeypatch.setattr(route_module, "_api_member_claims", actor_claims)
    monkeypatch.setattr(route_module, "apply_resident_camera_preferences", direct_apply)
    monkeypatch.setattr(route_module, "create_pending_confirmation", unexpected_confirmation)
    response = package_camera_settings_confirmation_endpoint(_settings())(
        home_id,
        device_id,
        PackageCameraSettingsInput(is_solar=True),
        _request(user_id),
    )

    assert response == {"status": "applied"}
    assert direct["actor_user_id"] == user_id
    assert direct["actor_member_id"] == resident_id
    assert direct["actor_role"] == "circle_member"
    assert direct["device_id"] == device_id
