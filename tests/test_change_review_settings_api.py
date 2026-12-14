"""Authenticated account-scoped Change Assistant review preference endpoints."""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest
from fastapi import Request
from pydantic import ValidationError
from services.api.routes import change_review_settings as route_module
from services.api.routes.change_review_settings import (
    ChangeReviewPreference,
    read_change_review_preference,
    update_change_review_preference,
)
from services.api.settings import Settings


class _Result:
    def __init__(self, row: tuple[object, ...] | None) -> None:
        self.row = row

    def fetchone(self) -> tuple[object, ...] | None:
        return self.row


class _Connection:
    def __init__(self, row: tuple[object, ...]) -> None:
        self.row = row
        self.query: str | None = None
        self.params: object = None

    def __enter__(self) -> _Connection:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def execute(self, query: str, params: object) -> _Result:
        self.query = query
        self.params = params
        return _Result(self.row)


def _request(user_id: UUID) -> Request:
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/account/change-review-preference",
            "headers": [],
            "state": {"user_id": user_id},
        }
    )


def _settings() -> Settings:
    return Settings(database_url="postgresql://unit-test", app_alembic_head="test")


def test_change_review_preference_reads_verified_account_setting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = uuid4()
    connection = _Connection((True,))

    def fake_connect(*_args: object, **_kwargs: object) -> _Connection:
        return connection

    monkeypatch.setattr(route_module, "connect", fake_connect)

    result = read_change_review_preference(_settings())(_request(user_id))

    assert result.require_change_review is True
    assert isinstance(connection.query, str)
    assert "WHERE id = %s" in connection.query
    assert connection.params == (user_id,)


def test_change_review_preference_updates_only_verified_account(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = uuid4()
    connection = _Connection((False,))

    def fake_connect(*_args: object, **_kwargs: object) -> _Connection:
        return connection

    monkeypatch.setattr(route_module, "connect", fake_connect)

    result = update_change_review_preference(_settings())(
        ChangeReviewPreference(require_change_review=False), _request(user_id)
    )

    assert result.require_change_review is False
    assert connection.params is not None
    parameters = connection.params
    assert isinstance(parameters, tuple)
    assert parameters[0] is False
    assert parameters[2] == user_id


def test_change_review_preference_rejects_extra_fields() -> None:
    with pytest.raises(ValidationError):
        ChangeReviewPreference.model_validate(
            {"require_change_review": False, "user_id": str(uuid4())}
        )
