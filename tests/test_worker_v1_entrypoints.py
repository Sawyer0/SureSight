"""V1 worker entrypoint coverage.

Requirement: V1 excludes check-in and emergency escalation workflows.
Scenario: User opens the V1 home experience. See
``openspec/changes/pivot-ring-alexa-camera-health/specs/single-holder-home-account/spec.md``.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import cast
from uuid import uuid4

import pytest
from psycopg import Connection
from services.worker import reconciler, runner
from services.worker.job_dispatch import process_job
from services.worker.main import create_app
from services.worker.settings import Settings
from services.worker.worker_metrics import WorkerMetrics

from suresight_core.jobs.job_records import WorkerJob

_RETIRED_JOB_KINDS = frozenset(
    {
        "check_in_due",
        "check_in_missed",
        "emergency_wave",
        "slo_evaluation",
    }
)


def _settings() -> Settings:
    return Settings(
        database_url="postgresql://localhost/test",
        app_alembic_head="head",
        weather_user_agent="SureSight test/0.1 (test@example.invalid)",
    )


def test_runner_does_not_claim_retired_checkin_emergency_or_slo_jobs() -> None:
    """Requirement: V1 excludes check-in and emergency escalation workflows."""
    job_kinds = cast(tuple[str, ...], runner._JOB_KINDS)  # pyright: ignore[reportPrivateUsage]
    scheduled_kinds = runner._SCHEDULED_JOB_KINDS  # pyright: ignore[reportPrivateUsage]
    assert _RETIRED_JOB_KINDS.isdisjoint(job_kinds)
    assert _RETIRED_JOB_KINDS.isdisjoint(scheduled_kinds)
    assert {
        "ring_link_lapsed",
        "camera_look",
        "package_watch",
        "alexa_change_report",
        "confirmation_resume",
    } <= set(job_kinds)


@pytest.mark.parametrize("kind", sorted(_RETIRED_JOB_KINDS))
def test_job_dispatch_rejects_retired_workflows(
    kind: str,
) -> None:
    """Scenario: User opens the V1 home experience; retired job rows are rejected."""
    job = WorkerJob(
        id=1,
        home_id=uuid4(),
        kind=kind,
        payload={},
        attempts=1,
        max_attempts=1,
        request_id="01JFX0W9D8KN7VJQCFP4Q0J5G2",
        parent_job_id=None,
        pending_children=0,
    )

    with pytest.raises(ValueError, match=f"Unsupported worker job kind: {kind}"):
        process_job(
            connection=None,  # type: ignore[arg-type]
            job=job,
            now=datetime(2026, 12, 13, tzinfo=UTC),
            settings=_settings(),
            providers={},
            metrics=WorkerMetrics(),
            camera_executor=None,
        )


def test_worker_metrics_omit_retired_checkin_and_emergency_series() -> None:
    """The worker no longer publishes check-in and emergency telemetry."""
    metrics = WorkerMetrics().snapshot()

    assert "worker_expected_check_ins_undelivered_total" not in metrics
    assert "worker_emergency_first_contacts_overdue_total" not in metrics
    assert "check_in_prompt_latency_seconds" not in metrics


def test_reconciler_does_not_queue_retired_workflows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Scenario: User opens the V1 home experience; no retired jobs are scheduled."""
    calls: list[str] = []

    class FakeConnection:
        def __enter__(self) -> FakeConnection:
            return self

        def __exit__(self, *_: object) -> None:
            return None

    connection = FakeConnection()

    def connect_fake(_dsn: str) -> Connection[tuple[object, ...]]:
        return cast(Connection[tuple[object, ...]], connection)

    monkeypatch.setattr(reconciler, "connect_worker_database", connect_fake)

    def recording_stub(name: str, result: object) -> Callable[..., object]:
        def run(*_args: object, **_kwargs: object) -> object:
            calls.append(name)
            return result

        return run

    for name, result in (
        ("reconcile_camera_schedules", 0),
        ("enqueue_sweep_deadlines", 0),
        ("reconcile_dead_camera_children", 0),
        ("recover_stuck_deliveries", 0),
        ("prune_worker_jobs", 0),
        ("queued_job_age_metrics", {}),
        ("dead_jobs_by_urgency", {"critical": 0, "ticket": 0}),
    ):
        monkeypatch.setattr(reconciler, name, recording_stub(name, result))
    for name in (
        "reconcile_daily_check_ins",
        "reconcile_slo_evaluations",
        "sweep_exhausted_emergencies",
    ):
        monkeypatch.setattr(reconciler, name, recording_stub(name, None), raising=False)

    reconciler.run_reconciler_once(
        _settings(),
        datetime(2026, 12, 13, tzinfo=UTC),
        {},
        WorkerMetrics(),
    )

    assert calls == [
        "reconcile_camera_schedules",
        "enqueue_sweep_deadlines",
        "reconcile_dead_camera_children",
        "recover_stuck_deliveries",
        "prune_worker_jobs",
        "queued_job_age_metrics",
        "dead_jobs_by_urgency",
    ]


def test_worker_keeps_ring_token_cleanup_without_confirmation_expiry_metrics() -> None:
    """The background cleanup serves Ring OAuth staging tokens, not approvals."""
    app = create_app(_settings())

    assert "ring_token_expiry" in app.state.worker_loop_health
    assert "confirmation_expiry" not in app.state.worker_loop_health
    assert hasattr(app.state, "ring_token_expiry_success_gauge")
    assert not hasattr(app.state, "confirmation_expiry_success_gauge")
