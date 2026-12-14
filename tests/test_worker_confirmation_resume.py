"""Durable confirmation resume jobs invoke the authenticated agent endpoint."""

from __future__ import annotations

import json
from typing import cast
from urllib.request import Request
from uuid import uuid4

import pytest
from psycopg import Connection
from pydantic import SecretStr
from services.worker import confirmation_resume_jobs
from services.worker.confirmation_resume_jobs import dispatch_confirmation_resume
from services.worker.settings import Settings

from suresight_core.domain.errors import SureSightError
from suresight_core.jobs.job_records import WorkerJob


class _Cursor:
    def __init__(self, row: tuple[object, ...]) -> None:
        self._row = row

    def fetchone(self) -> tuple[object, ...]:
        return self._row


class _Connection:
    def __init__(self, row: tuple[object, ...]) -> None:
        self.row = row

    def execute(self, query: str, params: tuple[object, ...]) -> _Cursor:
        assert "app.pending_confirmations" in query
        assert params == (self.row[0],)
        return _Cursor(self.row)


class _Response:
    status = 200

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *args: object) -> None:
        return None


def _fixture() -> tuple[WorkerJob, tuple[object, ...], Settings]:
    confirmation_id, home_id, member_id, user_id = (uuid4() for _ in range(4))
    thread_id = "thread-holder-1"
    job = WorkerJob(
        id=11,
        home_id=home_id,
        kind="confirmation_resume",
        payload={
            "confirmation_id": str(confirmation_id),
            "thread_id": thread_id,
            "action": "accept",
        },
        attempts=1,
        max_attempts=5,
        request_id="01J5T0W5N5BA1J8X9P7KX9YWZA",
        parent_job_id=None,
        pending_children=0,
    )
    row: tuple[object, ...] = (
        confirmation_id,
        home_id,
        member_id,
        user_id,
        "holder",
        True,
        False,
        "elicitation-1",
        thread_id,
        "app",
        "approved",
    )
    settings = Settings(
        database_url="postgresql://localhost/test",
        app_alembic_head="head",
        weather_user_agent="SureSight test/0.1 (test@example.invalid)",
        agent_internal_url="http://agent.test",
        agent_internal_token=SecretStr("test-agent-token"),
    )
    return job, row, settings


def test_confirmation_resume_posts_persisted_state_to_private_agent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job, row, settings = _fixture()
    requests: list[tuple[Request, float]] = []

    def fake_urlopen(request: Request, *, timeout: float) -> _Response:
        requests.append((request, timeout))
        return _Response()

    monkeypatch.setattr(confirmation_resume_jobs, "urlopen", fake_urlopen)
    result = dispatch_confirmation_resume(
        cast(Connection[tuple[object, ...]], _Connection(row)), job, settings
    )

    assert result == {
        "status": "resumed",
        "confirmation_id": str(row[0]),
        "action": "accept",
    }
    request, timeout = requests[0]
    assert request.full_url == "http://agent.test/internal/resume"
    assert timeout == 5.0
    assert request.get_header("X-suresight-agent-token") == "test-agent-token"
    assert request.data is not None
    payload = json.loads(cast(bytes, request.data).decode("utf-8"))
    assert payload["status"] == "approved"
    assert payload["thread_id"] == row[8]
    assert payload["user_id"] == str(row[3])
    assert payload["request_id"] == job.request_id


def test_confirmation_resume_rejects_job_for_a_different_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job, row, settings = _fixture()
    payload = dict(job.payload)
    payload["thread_id"] = "other-thread"
    mismatched_job = WorkerJob(
        id=job.id,
        home_id=job.home_id,
        kind=job.kind,
        payload=payload,
        attempts=job.attempts,
        max_attempts=job.max_attempts,
        request_id=job.request_id,
        parent_job_id=job.parent_job_id,
        pending_children=job.pending_children,
    )
    called = False

    def unexpected_urlopen(*args: object, **kwargs: object) -> _Response:
        nonlocal called
        called = True
        return _Response()

    monkeypatch.setattr(confirmation_resume_jobs, "urlopen", unexpected_urlopen)
    with pytest.raises(SureSightError, match="no longer matches"):
        dispatch_confirmation_resume(
            cast(Connection[tuple[object, ...]], _Connection(row)), mismatched_job, settings
        )
    assert called is False
