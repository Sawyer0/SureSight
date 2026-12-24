"""OpenSpec tasks 3.2 and 3.3: event checks are exact, bounded, and permission filtered."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import cast
from uuid import UUID, uuid4

import pytest
from psycopg import Connection
from services.worker import event_visual_checks
from services.worker.camera_contracts import CameraLookExecutor, CameraLookRequest, CameraLookResult
from services.worker.event_visual_checks import (
    _required_event_time,  # pyright: ignore[reportPrivateUsage]
    dispatch_camera_event_check,
)
from services.worker.settings import Settings
from services.worker.worker_metrics import WorkerMetrics

from suresight_core.channels.delivery_types import Channel, NotificationProvider
from suresight_core.jobs.job_records import WorkerJob


class _Cursor:
    def __init__(self, row: tuple[object, ...] | None) -> None:
        self.row = row

    def fetchone(self) -> tuple[object, ...] | None:
        return self.row

    def fetchall(self) -> list[tuple[object, ...]]:
        return [] if self.row is None else [self.row]


class _Connection:
    def __init__(
        self,
        camera_row: tuple[object, ...],
        recipient_row: tuple[object, ...],
        coverage_row: tuple[object, ...] | None = None,
    ) -> None:
        self.camera_row = camera_row
        self.recipient_row = recipient_row
        self.coverage_row = coverage_row or (
            "active",
            datetime(2026, 12, 12, 10, 31, tzinfo=UTC),
            datetime(2026, 12, 12, 10, 31, tzinfo=UTC),
        )
        self.queries: list[str] = []

    @contextmanager
    def transaction(self) -> Generator[None, None, None]:
        yield

    def execute(self, query: object, params: object) -> _Cursor:
        text_query = str(query)
        self.queries.append(text_query)
        if "ring_device_coverage" in text_query:
            return _Cursor(self.coverage_row)
        if "SELECT device.id, device.name" in text_query:
            return _Cursor(self.camera_row)
        if "SELECT id, role, can_look_in FROM app.members" in text_query:
            return _Cursor(self.recipient_row)
        raise AssertionError(f"Unexpected query: {text_query}")


class _Executor:
    def __init__(self, result: CameraLookResult) -> None:
        self.result = result
        self.request: CameraLookRequest | None = None

    def look(self, request: CameraLookRequest) -> CameraLookResult:
        self.request = request
        return self.result


def test_event_visual_check_parses_epoch_millisecond_text() -> None:
    """OpenSpec ring-event-ingestion: visual checks accept serialized epoch-ms values."""
    timestamp_text = "1699457230000"
    now = datetime.fromtimestamp(1_699_457_230_000 / 1000, UTC)

    assert _required_event_time({"provider_timestamp": timestamp_text}, now) == now


def _job(home_id: UUID, device_id: UUID, event_id: str, feature: str = "human") -> WorkerJob:
    return WorkerJob(
        id=12,
        home_id=home_id,
        kind="camera_event_check",
        payload={
            "device_id": str(device_id),
            "event_feature": feature,
            "event_id": event_id,
            "event_type": "motion_detected",
            "event_subtype": feature,
            "provider_timestamp": "2026-12-12T10:30:00Z",
        },
        attempts=1,
        max_attempts=3,
        request_id="01JGPQX0Y1Z9M5W3STAKF0V6RM",
        parent_job_id=None,
        pending_children=0,
    )


def test_event_visual_check_requests_event_frame_and_sends_camera_scoped_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenSpec tasks 3.2/3.3 keep each notification attached to one camera and time."""
    home_id, device_id, member_id = uuid4(), uuid4(), uuid4()
    connection = _Connection(
        (
            device_id,
            "Front door",
            "cam-1",
            "ring-camera-1",
            "wired",
            "none",
            None,
            [member_id],
        ),
        (member_id, "holder", False),
    )
    executor = _Executor(
        CameraLookResult("completed", "PRESENT", None, "frame-digest", None, "PRESENT")
    )
    observations: list[tuple[object, ...]] = []
    notices: list[tuple[object, ...]] = []

    def observe(*args: object, **kwargs: object) -> int | None:
        observations.append(args)
        return 1

    def notify(*args: object, **kwargs: object) -> str:
        notices.append(args)
        return "sent:1"

    def allow_consent(_connection: Connection[tuple[object, ...]], _home_id: UUID) -> bool:
        return True

    def ignore_light(*_args: object) -> None:
        return None

    monkeypatch.setattr(event_visual_checks, "look_in_consent_active", allow_consent)
    monkeypatch.setattr(event_visual_checks, "apply_quality_observation", observe)
    monkeypatch.setattr(event_visual_checks, "apply_camera_light_result", ignore_light)
    monkeypatch.setattr(event_visual_checks, "notify_members", notify)
    now = datetime(2026, 12, 12, 10, 31, tzinfo=UTC)

    result = dispatch_camera_event_check(
        cast(Connection[tuple[object, ...]], connection),
        _job(home_id, device_id, "event-1"),
        now,
        cast(CameraLookExecutor, executor),
        cast(dict[Channel, NotificationProvider], {}),
        cast(Settings, object()),
        WorkerMetrics(),
    )

    assert result["status"] == "present"
    assert result["device"] == "cam-1"
    assert result["observed_at"] == "2026-12-12T10:30:00+00:00"
    assert executor.request is not None
    assert executor.request.event_timestamp == datetime(2026, 12, 12, 10, 30, tzinfo=UTC)
    assert executor.request.question is not None
    assert "Answer exactly PRESENT, NOT_PRESENT, or UNCLEAR" in executor.request.question
    assert observations
    assert notices
    assert "Front door (cam-1)" in cast(str, notices[0][5])
    assert "PRESENT" not in cast(str, notices[0][5])


def test_event_visual_check_skips_model_and_alert_when_coverage_is_expired() -> None:
    """OpenSpec task 2.3: expired Ring coverage blocks camera checks and alerts."""
    home_id, device_id, member_id = uuid4(), uuid4(), uuid4()
    stale = datetime(2026, 12, 11, 9, 30, tzinfo=UTC)
    connection = _Connection(
        (
            device_id,
            "Front door",
            "cam-1",
            "ring-camera-1",
            "wired",
            "none",
            None,
            [member_id],
        ),
        (member_id, "holder", False),
        ("active", stale, stale),
    )
    executor = _Executor(
        CameraLookResult("completed", "PRESENT", None, "frame-digest", None, "PRESENT")
    )

    result = dispatch_camera_event_check(
        cast(Connection[tuple[object, ...]], connection),
        _job(home_id, device_id, "event-expired"),
        datetime(2026, 12, 12, 10, 31, tzinfo=UTC),
        cast(CameraLookExecutor, executor),
        cast(dict[Channel, NotificationProvider], {}),
        cast(Settings, object()),
        WorkerMetrics(),
    )

    assert result == {"status": "skipped_coverage_unavailable"}
    assert executor.request is None


@pytest.mark.parametrize(
    ("outcome", "answer", "expected"),
    [
        ("completed", "PRESENT", "present"),
        ("completed", "NOT_PRESENT", "not_present"),
        ("completed", "not sure", "unclear"),
        ("UNCLEAR", None, "unclear"),
    ],
)
def test_event_visual_answer_accepts_only_bounded_classification_tokens(
    outcome: str, answer: str | None, expected: str
) -> None:
    """OpenSpec task 3.2 returns unclear unless the model matches an exact result token."""
    assert event_visual_checks.event_classification(outcome, answer) == expected


def test_event_visual_output_rejects_missing_and_unknown_ring_vocabulary() -> None:
    """OpenSpec task 3.2 uses subtype only as a deterministic routing hint."""
    with pytest.raises(ValueError, match="does not match"):
        event_visual_checks.required_feature(
            {"event_feature": "human", "event_type": "motion_detected", "event_subtype": "vehicle"}
        )
    with pytest.raises(ValueError, match="unsupported feature"):
        event_visual_checks.required_feature(
            {
                "event_feature": "unknown",
                "event_type": "motion_detected",
                "event_subtype": "unknown",
            }
        )
