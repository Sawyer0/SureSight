"""Behavioral checks for OpenSpec worker-loop-supervision requirements."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import nullcontext
from time import monotonic
from typing import Any, cast

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.routing import APIRoute
from services.worker import status
from services.worker.settings import Settings
from services.worker.status import register_status_routes
from services.worker.supervision import LoopHealth


def test_loop_health_degrades_and_caps_exponential_backoff() -> None:
    """OpenSpec worker-loop-supervision: transient loop errors degrade after ten tries."""
    health = LoopHealth(poll_interval_seconds=1)
    delays = [health.failed() for _ in range(10)]

    assert delays == [1, 2, 4, 8, 16, 32, 60, 60, 60, 60]
    assert health.consecutive_failures == 10
    assert health.state == "degraded"


@pytest.mark.parametrize("failure", ["task_done", "degraded", "stale"])
def test_readyz_reports_unhealthy_worker_loop(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    """OpenSpec worker-loop-supervision: dead, degraded, and stale loops fail readiness."""
    health = LoopHealth(poll_interval_seconds=1)
    health.last_heartbeat_at = monotonic()
    if failure == "task_done":
        health.finished()
    elif failure == "degraded":
        health.state = "degraded"
    else:
        health.last_heartbeat_at -= 61

    def fake_connection(database_url: str) -> Any:
        assert database_url == "postgresql://unused"
        return nullcontext(object())

    def fake_readiness(connection: Any, expected_head: str) -> None:
        assert expected_head == "head"

    monkeypatch.setattr(status, "connect_worker_database", fake_connection)
    monkeypatch.setattr(status, "check_app_readiness", fake_readiness)
    app = FastAPI()
    register_status_routes(
        app,
        Settings.model_construct(database_url="postgresql://unused", app_alembic_head="head"),
        {"job_loop": health},
    )

    readyz_route = next(
        route for route in app.routes if isinstance(route, APIRoute) and route.path == "/readyz"
    )
    readyz = cast(Callable[[], dict[str, str]], readyz_route.endpoint)
    with pytest.raises(HTTPException) as error_info:
        readyz()
    assert error_info.value.status_code == 503
