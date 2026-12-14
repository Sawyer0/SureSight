"""Single-holder account access for camera setup previews."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from fastapi import HTTPException, Request
from pydantic import SecretStr
from services.api.routes import package_watch_preview
from services.api.settings import Settings

from support_keys import SureSightTestKeys
from suresight_core.authz.live_view_tokens import verify_live_view_ticket


class _Connection:
    def __init__(
        self,
        role: str = "holder",
        consented: bool = True,
        is_person_at_home: bool = False,
    ) -> None:
        self.role = role
        self.consented = consented
        self.is_person_at_home = is_person_at_home
        self.inserted: tuple[object, ...] | None = None
        self.queries: list[str] = []

    def __enter__(self) -> _Connection:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def execute(self, query: str, params: tuple[object, ...] = ()) -> _Result:
        self.queries.append(query)
        if "SELECT member.id FROM app.homes" in query:
            return _Result((MEMBER_ID,) if self.role == "holder" else None)
        if "SELECT is_person_at_home FROM app.members" in query:
            return _Result((self.is_person_at_home,))
        if "SELECT member.id, member.user_id FROM app.members" in query:
            return _Result((MEMBER_ID, USER_ID if self.role == "holder" else uuid4()))
        if "SELECT member.role, home.subscription_status" in query:
            return _Result((self.role, "active", True, True))
        if "purpose = 'look_in'" in query and "app.home_consents" in query:
            return _Result((self.consented,))
        if "SELECT device.id, device.name, device.is_online" in query:
            return _Result(
                None,
                [
                    (
                        DEVICE_ID,
                        "Front Door",
                        True,
                        "wired",
                        False,
                        False,
                        [0.1, 0.2, 0.8, 0.9],
                    )
                ],
            )
        if "SELECT device.name, device.is_online, device.encryption_mode" in query:
            assert params == (DEVICE_ID, HOME_ID)
            return _Result(("Front Door", True, "none"))
        if "INSERT INTO app.live_camera_sessions" in query:
            self.inserted = params
            return _Result(None)
        raise AssertionError(f"Unexpected query: {query}")


class _Result:
    def __init__(
        self,
        row: tuple[object, ...] | None,
        rows: list[tuple[object, ...]] | None = None,
    ) -> None:
        self.row = row
        self.rows = rows or ([] if row is None else [row])

    def fetchone(self) -> tuple[object, ...] | None:
        return self.row

    def fetchall(self) -> list[tuple[object, ...]]:
        return self.rows


USER_ID, MEMBER_ID, HOME_ID, DEVICE_ID = uuid4(), uuid4(), uuid4(), uuid4()


def _settings(keys: SureSightTestKeys) -> Settings:
    return Settings(
        database_url="postgresql://localhost/test",
        app_alembic_head="head",
        app_origin="https://suresight.example",
        live_view_signing_key=SecretStr(keys.text("live-view-signing")),
    )


def _request() -> Request:
    scope: dict[str, object] = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "https",
        "path": "/preview",
        "raw_path": b"/preview",
        "query_string": b"",
        "headers": [],
        "client": ("127.0.0.1", 1234),
        "server": ("suresight.example", 443),
    }
    request = Request(scope)
    request.state.user_id = USER_ID
    return request


def test_package_preview_issues_session_bound_single_use_ticket(
    monkeypatch: pytest.MonkeyPatch,
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """Caller identity comes from the verified session (`single-holder-home-account`)."""
    connection = _Connection(is_person_at_home=False)

    @contextmanager
    def connect_fake(*_args: object, **_kwargs: object) -> Generator[_Connection]:
        yield connection

    monkeypatch.setattr(package_watch_preview, "connect", connect_fake)
    payload = package_watch_preview.package_watch_preview_endpoint(_settings(suresight_test_keys))(
        HOME_ID, DEVICE_ID, _request()
    )
    claims = verify_live_view_ticket(
        payload["ticket"],
        suresight_test_keys.text("live-view-signing").encode(),
        now=int(datetime.now(UTC).timestamp()),
    )
    assert payload["camera_name"] == "Front Door"
    assert claims.user_id == USER_ID
    assert claims.member_id == MEMBER_ID
    assert claims.home_id == HOME_ID
    assert claims.camera_id == DEVICE_ID
    assert claims.role == "holder"
    assert claims.is_person_at_home is False
    assert not any(
        "SELECT is_person_at_home FROM app.members" in query for query in connection.queries
    )
    assert connection.inserted is not None
    assert connection.inserted[0] == claims.jti
    assert connection.inserted[1:6] == (USER_ID, MEMBER_ID, HOME_ID, DEVICE_ID, "holder")
    assert connection.inserted[6] is False


def test_package_preview_rejects_non_holder_membership(
    monkeypatch: pytest.MonkeyPatch,
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """Only the verified account holder can request a preview (`single-holder-home-account`)."""
    connection = _Connection(role="circle_member")

    @contextmanager
    def connect_fake(*_args: object, **_kwargs: object) -> Generator[_Connection]:
        yield connection

    monkeypatch.setattr(package_watch_preview, "connect", connect_fake)
    endpoint = package_watch_preview.package_watch_preview_endpoint(_settings(suresight_test_keys))
    with pytest.raises(HTTPException) as caught:
        endpoint(HOME_ID, DEVICE_ID, _request())
    assert caught.value.status_code == 403
    assert connection.inserted is None


def test_package_preview_requires_camera_consent(
    monkeypatch: pytest.MonkeyPatch,
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """Package setup preview requires the account holder's camera consent."""
    connection = _Connection(consented=False)

    @contextmanager
    def connect_fake(*_args: object, **_kwargs: object) -> Generator[_Connection]:
        yield connection

    monkeypatch.setattr(package_watch_preview, "connect", connect_fake)
    endpoint = package_watch_preview.package_watch_preview_endpoint(_settings(suresight_test_keys))
    with pytest.raises(HTTPException) as caught:
        endpoint(HOME_ID, DEVICE_ID, _request())
    assert caught.value.status_code == 409
    assert connection.inserted is None


def test_package_preview_does_not_require_alexa_sensor_consent(
    monkeypatch: pytest.MonkeyPatch,
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """Package camera preview requires camera consent without requiring Alexa consent."""
    connection = _Connection(consented=True, is_person_at_home=False)

    @contextmanager
    def connect_fake(*_args: object, **_kwargs: object) -> Generator[_Connection]:
        yield connection

    monkeypatch.setattr(package_watch_preview, "connect", connect_fake)
    payload = package_watch_preview.package_watch_preview_endpoint(_settings(suresight_test_keys))(
        HOME_ID, DEVICE_ID, _request()
    )
    assert payload["camera_name"] == "Front Door"


def test_package_camera_list_returns_only_validated_home_camera_settings(
    monkeypatch: pytest.MonkeyPatch,
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """OpenSpec 4.3: camera setup choices are restricted to the verified active home."""
    connection = _Connection()

    @contextmanager
    def connect_fake(*_args: object, **_kwargs: object) -> Generator[_Connection]:
        yield connection

    monkeypatch.setattr(package_watch_preview, "connect", connect_fake)
    cameras = package_watch_preview.package_camera_list_endpoint(_settings(suresight_test_keys))(
        HOME_ID, _request()
    )
    assert cameras == {
        "cameras": [
            {
                "deviceId": str(DEVICE_ID),
                "name": "Front Door",
                "online": True,
                "powerSource": "wired",
                "isSolar": False,
                "packageWatchEnabled": False,
                "packageCropBbox": [0.1, 0.2, 0.8, 0.9],
            }
        ]
    }


def test_package_preview_does_not_notify_another_home_role(
    monkeypatch: pytest.MonkeyPatch,
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """V1 has no manager access or cross-role approval flow (`single-holder-home-account`)."""
    connection = _Connection(role="manager")

    @contextmanager
    def connect_fake(*_args: object, **_kwargs: object) -> Generator[_Connection]:
        yield connection

    monkeypatch.setattr(package_watch_preview, "connect", connect_fake)

    endpoint = package_watch_preview.package_watch_preview_endpoint(_settings(suresight_test_keys))
    with pytest.raises(HTTPException) as caught:
        endpoint(HOME_ID, DEVICE_ID, _request())
    assert caught.value.status_code == 403
    assert connection.inserted is None
