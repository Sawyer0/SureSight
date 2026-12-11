"""Coverage for Stage 4 worker alert signals and bounded labels."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import cast

from psycopg import Connection
from services.worker.reconciler import (
    count_overdue_emergency_first_contacts,
    count_undelivered_expected_check_ins,
    dead_jobs_by_urgency,
    queued_job_age_metrics,
)
from services.worker.worker_metrics import WorkerMetrics


class FakeConnection:
    def __init__(self, *, rows: list[tuple[object, ...]]) -> None:
        self.rows = rows
        self.query = ""
        self.params: tuple[object, ...] = ()

    def execute(self, query: str, params: tuple[object, ...] = ()) -> FakeConnection:
        self.query = query
        self.params = params
        return self

    def fetchone(self) -> tuple[object, ...] | None:
        return self.rows[0] if self.rows else None

    def fetchall(self) -> list[tuple[object, ...]]:
        return self.rows


def test_stage4_alert_counts_expected_checkins_without_sent_delivery() -> None:
    """Stage 4 task 2.2: expected check-ins without a send after ten minutes page."""
    connection = FakeConnection(rows=[(2,)])
    now = datetime(2026, 12, 11, 12, tzinfo=UTC)

    assert (
        count_undelivered_expected_check_ins(cast(Connection[tuple[object, ...]], connection), now)
        == 2
    )
    assert connection.params == (now, now)
    assert "check_in.scheduled_for <= %s - interval '10 minutes'" in connection.query
    assert "home.checkins_enabled IS TRUE" in connection.query
    assert "delivery.status = 'sent'" in connection.query
    assert "delivery.request_id = job.request_id" in connection.query
    assert "job.home_id = check_in.home_id" in connection.query
    assert "delivery.sent_at IS NOT NULL" in connection.query
    assert "delivery.sent_at >= check_in.scheduled_for" in connection.query
    assert "delivery.sent_at <= %s" in connection.query


def test_stage4_alert_queues_page_by_critical_job_kind_and_urgency_counts() -> None:
    """Stage 4 task 2.2: dead safety jobs page while routine jobs route as tickets."""
    connection = FakeConnection(rows=[("critical", 2), ("ticket", 3)])
    counts = dead_jobs_by_urgency(cast(Connection[tuple[object, ...]], connection))

    assert counts == {"critical": 2, "ticket": 3}
    assert "kind LIKE 'emergency%'" in connection.query
    assert "'confirmation_resume'" in connection.query
    assert "status = 'dead'" in connection.query
    metrics = WorkerMetrics()
    metrics.dead_jobs_by_urgency = counts
    assert metrics.snapshot()["worker_dead_jobs_total"] == counts


def test_stage4_alert_counts_emergencies_past_first_contact_deadline() -> None:
    """Stage 4 task 2.2: no first sent contact within sixty seconds pages."""
    connection = FakeConnection(rows=[(1,)])
    now = datetime(2026, 12, 11, 12, tzinfo=UTC)

    assert (
        count_overdue_emergency_first_contacts(
            cast(Connection[tuple[object, ...]], connection), now
        )
        == 1
    )
    assert connection.params == (now, now, now)
    assert "interval '60 seconds'" in connection.query
    assert "delivery.sent_at >= emergency.created_at" in connection.query
    assert "delivery.sent_at <= %s" in connection.query
    assert "delivery.kind = 'emergency'" in connection.query
    assert "delivery.status = 'sent'" in connection.query


def test_stage4_alert_exports_critical_job_queue_age_with_bounded_kinds() -> None:
    """Stage 4 task 2.2: oldest critical queued-job ages stay low-cardinality."""
    connection = FakeConnection(rows=[("check_in_due", 301.0), ("emergency_wave", 50.0)])
    now = datetime(2026, 12, 11, 12, tzinfo=UTC)
    metrics = WorkerMetrics()
    metrics.oldest_queued = queued_job_age_metrics(
        cast(Connection[tuple[object, ...]], connection), now
    )

    assert metrics.oldest_queued == {"check_in_due": 301.0, "emergency_wave": 50.0}
    assert "status = 'queued'" in connection.query
    assert "GROUP BY kind" in connection.query
