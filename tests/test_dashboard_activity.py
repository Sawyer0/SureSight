"""OpenSpec: camera-status-dashboard / private alerts and coverage-check history."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import cast
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.routing import APIRoute
from services.api.routes import dashboard_activity as route_module
from services.api.routes.dashboard_activity import (
    dashboard_activity_endpoint,
    register_dashboard_activity_routes,
)
from services.api.settings import Settings


class _Rows:
    def __init__(self, rows: Sequence[tuple[object, ...]]) -> None:
        self.rows = list(rows)

    def fetchall(self) -> list[tuple[object, ...]]:
        return list(self.rows)


class _Connection:
    def __init__(self, alerts: list[tuple[object, ...]], checks: list[tuple[object, ...]]) -> None:
        self.alerts = alerts
        self.checks = checks
        self.queries: list[str] = []

    def __enter__(self) -> _Connection:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def execute(self, query: str, _params: object) -> _Rows:
        self.queries.append(query)
        if "condition_alert_outbox" in query:
            return _Rows(self.alerts)
        if "camera_health_observations" in query:
            return _Rows(self.checks)
        raise AssertionError(f"Unexpected dashboard activity query: {query}")


def _request(user_id: UUID) -> Request:
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/",
            "headers": [],
            "state": {"user_id": user_id},
        }
    )


def _settings() -> Settings:
    return Settings(database_url="postgresql://unit-test", app_alembic_head="test")


def test_dashboard_activity_returns_sent_alerts_and_private_camera_checks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sent recoveries and app-only camera outcomes come from existing durable rows."""
    home_id, user_id, event_id, member_id = (uuid4() for _ in range(4))
    delivered_at = datetime(2026, 12, 13, 12, tzinfo=UTC)
    checked_at = datetime(2026, 12, 13, 11, 59, tzinfo=UTC)
    connection = _Connection(
        [
            (
                event_id,
                "camera_offline",
                "recovered",
                "Driveway",
                "Driveway is back online.",
                delivered_at,
                "email",
            )
        ],
        [("Driveway", "clear", checked_at)],
    )
    captured: dict[str, tuple[UUID, UUID]] = {}

    def fake_connect(*_args: object, **_kwargs: object) -> _Connection:
        return connection

    monkeypatch.setattr(route_module, "connect", cast(Callable[..., object], fake_connect))

    def allow_holder(_connection: object, selected_home: UUID, selected_user: UUID) -> UUID:
        captured["holder"] = (selected_home, selected_user)
        return member_id

    monkeypatch.setattr(route_module, "account_holder_member_id", allow_holder)
    result = dashboard_activity_endpoint(_settings())(home_id, _request(user_id))

    assert captured["holder"] == (home_id, user_id)
    assert result == {
        "alerts": [
            {
                "event_id": str(event_id),
                "condition": "camera_offline",
                "transition": "recovered",
                "camera_name": "Driveway",
                "message": "Driveway is back online.",
                "delivered_at": delivered_at.isoformat(),
                "channel": "email",
            }
        ],
        "coverage_checks": [
            {
                "camera_name": "Driveway",
                "outcome": "clear",
                "checked_at": checked_at.isoformat(),
            }
        ],
    }
    assert all("provider_event_id" not in str(row) for row in result.values())
    assert "raw" not in str(result).lower()


def test_dashboard_activity_requires_holder_access(monkeypatch: pytest.MonkeyPatch) -> None:
    """A verified session for another user cannot read a home's private activity."""
    home_id = uuid4()

    def fake_connect(*_args: object, **_kwargs: object) -> _Connection:
        return _Connection([], [])

    monkeypatch.setattr(route_module, "connect", cast(Callable[..., object], fake_connect))

    def deny_holder(_connection: object, _home_id: UUID, _user_id: UUID) -> UUID:
        raise HTTPException(status_code=403, detail="Active account-holder access is required")

    monkeypatch.setattr(route_module, "account_holder_member_id", deny_holder)
    with pytest.raises(HTTPException) as error:
        dashboard_activity_endpoint(_settings())(home_id, _request(uuid4()))
    assert error.value.status_code == 403


def test_dashboard_activity_route_is_registered_as_app_api() -> None:
    """The dashboard activity view is an authenticated API route, not an Alexa tool."""
    app = FastAPI()
    register_dashboard_activity_routes(app, _settings())
    routes = [
        route
        for route in app.routes
        if isinstance(route, APIRoute) and route.path == "/homes/{home_id}/activity"
    ]
    assert len(routes) == 1
    assert routes[0].methods == {"GET"}
