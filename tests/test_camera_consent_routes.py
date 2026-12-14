"""Camera consent routes remain independent of Alexa and household presence."""

from __future__ import annotations

from contextlib import nullcontext
from uuid import UUID, uuid4

import pytest
from services.api.routes import camera_consent as route
from services.api.settings import Settings
from starlette.requests import Request


class _Connection:
    def __init__(self, accepted: bool = False) -> None:
        self.accepted = accepted
        self.query = ""

    def __enter__(self) -> _Connection:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def transaction(self):
        return nullcontext()

    def execute(self, query: str, _params: tuple[object, ...]) -> _Connection:
        self.query = query
        return self

    def fetchone(self) -> tuple[bool]:
        return (self.accepted,)


def _request(user_id: UUID) -> Request:
    request = Request(
        {"type": "http", "method": "POST", "path": "/", "headers": [], "query_string": b""}
    )
    request.state.user_id = user_id
    return request


def test_camera_consent_status_reads_holder_look_in_consent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id, member_id, home_id = uuid4(), uuid4(), uuid4()
    connection = _Connection(accepted=True)

    def connect(*_args: object, **_kwargs: object) -> _Connection:
        return connection

    def holder_member(*_args: object) -> UUID:
        return member_id

    monkeypatch.setattr(route, "connect", connect)
    monkeypatch.setattr(route, "account_holder_member_id", holder_member)

    result = route.get_camera_consent_endpoint(
        Settings(database_url="postgresql://test", app_alembic_head="test")
    )(home_id, _request(user_id))

    assert result == {"accepted": True}
    assert "purpose = 'look_in'" in connection.query


def test_camera_consent_records_account_holder_choice_independent_of_presence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id, member_id, home_id = uuid4(), uuid4(), uuid4()
    connection = _Connection()
    captured: dict[str, object] = {}

    def connect(*_args: object, **_kwargs: object) -> _Connection:
        return connection

    def holder_member(*_args: object) -> UUID:
        return member_id

    monkeypatch.setattr(route, "connect", connect)
    monkeypatch.setattr(route, "account_holder_member_id", holder_member)

    def record(_connection: object, **kwargs: object) -> None:
        captured.update(kwargs)

    monkeypatch.setattr(route, "record_account_holder_consent", record)
    result = route.set_camera_consent_endpoint(
        Settings(database_url="postgresql://test", app_alembic_head="test")
    )(home_id, route.CameraConsentInput(accepted=True), _request(user_id))

    assert result == {"accepted": True}
    assert captured["member_id"] == member_id
    assert captured["user_id"] == user_id
    assert captured["purpose"] == "look_in"
    assert captured["accepted"] is True
