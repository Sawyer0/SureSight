"""Focused Stage 4 task 1.2 entitlement checks across worker and MCP boundaries."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import cast
from uuid import uuid4

import pytest
from psycopg import Connection
from services.worker import job_dispatch
from services.worker.camera_contracts import CameraLookExecutor
from services.worker.settings import Settings
from services.worker.watch_jobs import dispatch_camera_look
from services.worker.worker_metrics import WorkerMetrics

from suresight_core.jobs.ids import new_ulid
from suresight_core.jobs.job_records import WorkerJob


class FakeConnection:
    """Return a configured home subscription state for worker domain checks."""

    def __init__(self, status: str) -> None:
        self.status = status
        self.query_count = 0

    def execute(self, _query: str, _parameters: tuple[object, ...]) -> FakeConnection:
        self.query_count += 1
        return self

    def fetchone(self) -> tuple[str]:
        return (self.status,)


def _job(kind: str) -> WorkerJob:
    return WorkerJob(
        id=1,
        home_id=uuid4(),
        kind=kind,
        payload={"check_in_id": str(uuid4())},
        attempts=1,
        max_attempts=5,
        request_id=new_ulid(),
        parent_job_id=None,
        pending_children=0,
    )


def _settings() -> Settings:
    return Settings.model_construct(app_env="test", billing_staging_override=False)


@pytest.mark.parametrize("status", ["lapsed", "canceled"])
def test_stage4_task_1_2_stops_paid_worker_automation(status: str) -> None:
    """Stage 4 task 1.2: inactive homes skip recurring camera and sweep work."""
    connection = FakeConnection(status)

    result = job_dispatch.process_job(
        cast(Connection[tuple[object, ...]], connection),
        _job("watch"),
        datetime.now(UTC),
        _settings(),
        {},
        WorkerMetrics(),
        None,
    )

    assert result == {"status": "skipped_subscription_inactive"}
    assert connection.query_count == 1


def test_stage4_task_1_2_check_in_missed_bypasses_entitlement_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stage 4 task 1.2: missed check-ins still reach emergency escalation logic."""
    connection = FakeConnection("canceled")
    job = _job("check_in_missed")

    def return_escalated(
        _connection: Connection[tuple[object, ...]], _job: WorkerJob, _now: datetime
    ) -> dict[str, object]:
        return {"status": "escalated"}

    monkeypatch.setattr(job_dispatch, "dispatch_missed_check_in", return_escalated)

    result = job_dispatch.process_job(
        cast(Connection[tuple[object, ...]], connection),
        job,
        datetime.now(UTC),
        _settings(),
        {},
        WorkerMetrics(),
        None,
    )

    assert result == {"status": "escalated"}
    assert connection.query_count == 0


def test_stage4_task_1_2_unknown_home_subscription_fails_loudly() -> None:
    """Stage 4 task 1.2: malformed entitlement state does not enable automation."""
    connection = FakeConnection("unknown")

    with pytest.raises(ValueError, match="not recognized"):
        job_dispatch.process_job(
            cast(Connection[tuple[object, ...]], connection),
            _job("camera_look"),
            datetime.now(UTC),
            _settings(),
            {},
            WorkerMetrics(),
            None,
        )


@pytest.mark.parametrize(
    ("encryption_mode", "expected_status"),
    [("take", "skipped_take_metadata_only"), ("e2ee", "skipped_e2ee_metadata_only")],
)
def test_stage4_task_2_1_encrypted_camera_falls_back_without_capture(
    encryption_mode: str, expected_status: str
) -> None:
    """Stage 4 task 2.1: TAKE and E2EE camera looks stop before media capture."""

    class CameraConnection:
        def execute(self, _query: str, _parameters: tuple[object, ...]) -> CameraConnection:
            return self

        def fetchone(self) -> tuple[object, ...]:
            return ("ring-camera", None, "wired", encryption_mode, True, True, None)

    device_id = uuid4()
    job = WorkerJob(
        id=2,
        home_id=uuid4(),
        kind="camera_look",
        payload={"device_id": str(device_id)},
        attempts=1,
        max_attempts=5,
        request_id=new_ulid(),
        parent_job_id=None,
        pending_children=0,
    )

    result = dispatch_camera_look(
        cast(Connection[tuple[object, ...]], CameraConnection()),
        job,
        datetime.now(UTC),
        cast(CameraLookExecutor, object()),
    )

    assert result == {"status": expected_status}
