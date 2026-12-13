"""Coverage for Stage 4 worker alert signals and bounded labels."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import cast

from psycopg import Connection
from services.worker.reconciler import (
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


def test_stage4_alert_queues_page_by_critical_job_kind_and_urgency_counts() -> None:
    """Ring-link failures stay critical; retired safety jobs have no metric labels."""
    connection = FakeConnection(rows=[("critical", 1), ("ticket", 3)])
    counts = dead_jobs_by_urgency(cast(Connection[tuple[object, ...]], connection))

    assert counts == {"critical": 1, "ticket": 3}
    assert "ring_link_lapsed" in connection.query
    assert "check_in" not in connection.query
    assert "emergency" not in connection.query
    assert "status = 'dead'" in connection.query
    metrics = WorkerMetrics()
    metrics.dead_jobs_by_urgency = counts
    assert metrics.snapshot()["worker_dead_jobs_total"] == counts


def test_stage4_alert_exports_critical_job_queue_age_with_bounded_kinds() -> None:
    """Queued-job ages remain bounded to current Ring and camera job kinds."""
    connection = FakeConnection(rows=[("ring_link_lapsed", 50.0), ("camera_look", 301.0)])
    now = datetime(2026, 12, 11, 12, tzinfo=UTC)
    metrics = WorkerMetrics()
    metrics.oldest_queued = queued_job_age_metrics(
        cast(Connection[tuple[object, ...]], connection), now
    )

    assert metrics.oldest_queued == {"ring_link_lapsed": 50.0, "camera_look": 301.0}
    assert "status = 'queued'" in connection.query
    assert "GROUP BY kind" in connection.query
