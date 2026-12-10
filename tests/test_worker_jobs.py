"""Real-Postgres tests for worker-job concurrency, fencing, and retention."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from psycopg import connect
from psycopg.errors import UniqueViolation

from database_settings import DatabaseSettings
from suresight_core.jobs import worker_heartbeat
from suresight_core.jobs.ids import new_ulid, require_ulid
from suresight_core.jobs.worker_heartbeat import WorkerLeaseLostError, run_with_heartbeat
from suresight_core.jobs.worker_jobs import (
    claim_worker_job,
    complete_worker_job,
    enqueue_worker_job,
    fail_worker_job,
    heartbeat_worker_job,
    prune_worker_jobs,
)


def _dsn() -> str:
    """Load the configured real-Postgres test URL."""
    return DatabaseSettings.load().database_url


@pytest.fixture
def created_job_ids() -> Iterator[list[int]]:
    """Track and remove test jobs in reverse insert order after each test."""
    job_ids: list[int] = []
    yield job_ids
    with connect(_dsn()) as connection:
        for job_id in reversed(job_ids):
            connection.execute("DELETE FROM app.worker_jobs WHERE id = %s", (job_id,))


def _enqueue(
    created_job_ids: list[int],
    *,
    run_at: datetime,
    idempotency_key: str | None = None,
    max_attempts: int = 3,
    parent_job_id: int | None = None,
    traceparent: str | None = None,
) -> int:
    """Insert a minimal durable test job."""
    with connect(_dsn()) as connection:
        job_id = enqueue_worker_job(
            connection,
            kind="check_in_due",
            payload={"test": True},
            run_at=run_at,
            idempotency_key=idempotency_key,
            max_attempts=max_attempts,
            parent_job_id=parent_job_id,
            traceparent=traceparent,
        )
    created_job_ids.append(job_id)
    return job_id


def test_claimed_job_preserves_traceparent_and_nullable_default(
    created_job_ids: list[int],
) -> None:
    """OpenSpec distributed-tracing-and-telemetry: jobs persist nullable trace context."""
    now = datetime.now(UTC)
    traceparent = "00-0123456789abcdef0123456789abcdef-0123456789abcdef-01"
    traced_id = _enqueue(created_job_ids, run_at=now, traceparent=traceparent)
    untraced_id = _enqueue(created_job_ids, run_at=now)

    with connect(_dsn()) as connection:
        traced = claim_worker_job(connection, "worker-traced", now, job_id=traced_id)
        untraced = claim_worker_job(connection, "worker-untraced", now, job_id=untraced_id)

    assert traced is not None and traced.traceparent == traceparent
    assert untraced is not None and untraced.traceparent is None


def test_ulid_generation_and_validation() -> None:
    """Generated request identifiers are valid Crockford Base32 ULIDs."""
    first = new_ulid()
    second = new_ulid()
    assert len(first) == 26
    assert require_ulid(first) == first
    assert first != second
    with pytest.raises(ValueError):
        require_ulid("not-a-ulid")


def test_duplicate_idempotency_key_is_rejected(created_job_ids: list[int]) -> None:
    """Postgres UNIQUE(idempotency_key) rejects a duplicate enqueue."""
    now = datetime.now(UTC)
    idempotency_key = f"worker-idem-{new_ulid()}"
    _enqueue(created_job_ids, run_at=now, idempotency_key=idempotency_key)
    with connect(_dsn()) as connection, pytest.raises(UniqueViolation):
        enqueue_worker_job(
            connection,
            kind="check_in_due",
            payload={},
            run_at=now,
            idempotency_key=idempotency_key,
        )


def test_parallel_claims_are_disjoint(created_job_ids: list[int]) -> None:
    """Concurrent workers claim separate due jobs through SKIP LOCKED."""
    now = datetime.now(UTC)
    job_ids = {_enqueue(created_job_ids, run_at=now) for _ in range(20)}

    def claim(worker_number: int) -> int | None:
        with connect(_dsn()) as connection:
            job = claim_worker_job(connection, f"worker-{worker_number}", now)
            return None if job is None else job.id

    with ThreadPoolExecutor(max_workers=8) as executor:
        claimed = list(executor.map(claim, range(20)))
    claimed_ids = [job_id for job_id in claimed if job_id is not None]
    assert len(claimed_ids) == len(set(claimed_ids)) == 20
    assert set(claimed_ids) == job_ids


def test_expired_lease_is_reclaimed_and_old_worker_is_fenced(
    created_job_ids: list[int],
) -> None:
    """A reclaimed lease increments attempts and rejects stale completion/failure."""
    now = datetime.now(UTC)
    job_id = _enqueue(created_job_ids, run_at=now)
    with connect(_dsn()) as connection:
        first = claim_worker_job(connection, "worker-old", now)
    assert first is not None and first.id == job_id and first.attempts == 1

    reclaimed_at = now + timedelta(seconds=181)
    with connect(_dsn()) as connection:
        second = claim_worker_job(connection, "worker-new", reclaimed_at)
    assert second is not None and second.id == job_id and second.attempts == 2

    with connect(_dsn()) as connection:
        assert not complete_worker_job(connection, job_id, "worker-old", {}, reclaimed_at)
        assert fail_worker_job(connection, job_id, "worker-old", "stale", reclaimed_at) is None
        assert heartbeat_worker_job(connection, job_id, "worker-new", reclaimed_at)
        assert complete_worker_job(connection, job_id, "worker-new", {"ok": True}, reclaimed_at)


def test_failure_after_max_attempts_marks_job_dead(created_job_ids: list[int]) -> None:
    """The final allowed attempt transitions to dead instead of being requeued."""
    now = datetime.now(UTC)
    job_id = _enqueue(created_job_ids, run_at=now, max_attempts=1)
    with connect(_dsn()) as connection:
        claimed = claim_worker_job(connection, "worker-final", now)
        assert claimed is not None and claimed.attempts == 1
        assert fail_worker_job(connection, job_id, "worker-final", "terminal", now) == "dead"
        row = connection.execute(
            "SELECT status, locked_by, lease_until FROM app.worker_jobs WHERE id = %s",
            (job_id,),
        ).fetchone()
    assert row == ("dead", None, None)


def test_retryable_failure_sets_exponential_backoff(created_job_ids: list[int]) -> None:
    """Nonterminal failures requeue after the first five-second backoff."""
    now = datetime.now(UTC)
    job_id = _enqueue(created_job_ids, run_at=now, max_attempts=2)
    with connect(_dsn()) as connection:
        claimed = claim_worker_job(connection, "worker-retry", now)
        assert claimed is not None
        assert (
            fail_worker_job(
                connection,
                job_id,
                "worker-retry",
                "temporary",
                now,
                jitter=lambda: 0.5,
            )
            == "queued"
        )
        row = connection.execute(
            "SELECT run_at, locked_by, lease_until FROM app.worker_jobs WHERE id = %s",
            (job_id,),
        ).fetchone()
    assert row is not None
    assert row[0] == now + timedelta(seconds=5)
    assert row[1:] == (None, None)


@pytest.mark.parametrize(
    ("jitter_fraction", "expected_seconds"),
    ((0.0, 2.5), (1.0, 7.5)),
)
def test_retry_backoff_jitter_is_bounded_and_injectable(
    created_job_ids: list[int], jitter_fraction: float, expected_seconds: float
) -> None:
    """Retry scheduling applies deterministic injected jitter to its capped delay."""
    now = datetime.now(UTC)
    job_id = _enqueue(created_job_ids, run_at=now, max_attempts=2)
    with connect(_dsn()) as connection:
        claim_worker_job(connection, "worker-jitter", now)
        assert (
            fail_worker_job(
                connection,
                job_id,
                "worker-jitter",
                "temporary",
                now,
                jitter=lambda: jitter_fraction,
            )
            == "queued"
        )
        row = connection.execute(
            "SELECT run_at FROM app.worker_jobs WHERE id = %s", (job_id,)
        ).fetchone()
    assert row == (now + timedelta(seconds=expected_seconds),)


def test_retry_backoff_rejects_invalid_jitter_source(created_job_ids: list[int]) -> None:
    """An invalid random source fails before mutating the durable job row."""
    now = datetime.now(UTC)
    job_id = _enqueue(created_job_ids, run_at=now, max_attempts=2)
    with connect(_dsn()) as connection:
        claim_worker_job(connection, "worker-jitter", now)
        with pytest.raises(ValueError, match="between zero and one"):
            fail_worker_job(
                connection,
                job_id,
                "worker-jitter",
                "temporary",
                now,
                jitter=lambda: 1.5,
            )


def test_retention_deletes_children_before_parents(created_job_ids: list[int]) -> None:
    """Leaf-first pruning satisfies the self-referencing RESTRICT constraint."""
    now = datetime.now(UTC)
    root_id = _enqueue(created_job_ids, run_at=now)
    child_id = _enqueue(created_job_ids, run_at=now, parent_job_id=root_id)
    leaf_id = _enqueue(created_job_ids, run_at=now, parent_job_id=child_id)
    with connect(_dsn()) as connection:
        connection.execute(
            "UPDATE app.worker_jobs SET status = 'completed', updated_at = %s WHERE id = ANY(%s)",
            (now - timedelta(days=31), [root_id, child_id, leaf_id]),
        )
        assert prune_worker_jobs(connection, now) == 3
        remaining = connection.execute(
            "SELECT count(*) FROM app.worker_jobs WHERE id = ANY(%s)",
            ([root_id, child_id, leaf_id],),
        ).fetchone()
    assert remaining == (0,)


@pytest.mark.asyncio
async def test_media_tasks_respect_semaphore_limit() -> None:
    """The async worker wrapper never exceeds the provided media semaphore."""
    semaphore = asyncio.Semaphore(2)
    active = 0
    peak = 0

    async def operation() -> int:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        active -= 1
        return active

    results = await asyncio.gather(
        *(run_with_heartbeat(operation, lambda: True, semaphore) for _ in range(8))
    )
    assert len(results) == 8
    assert peak == 2


@pytest.mark.asyncio
async def test_long_media_task_renews_lease_and_stops_when_fenced(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Long work receives periodic heartbeats and is cancelled when fencing fails."""
    monkeypatch.setattr(worker_heartbeat, "_HEARTBEAT_INTERVAL", 0.01)
    heartbeat_count = 0

    def heartbeat() -> bool:
        nonlocal heartbeat_count
        heartbeat_count += 1
        return heartbeat_count < 2

    async def operation() -> str:
        await asyncio.sleep(1)
        return "finished"

    with pytest.raises(WorkerLeaseLostError):
        await run_with_heartbeat(operation, heartbeat, asyncio.Semaphore(1))
    assert heartbeat_count == 2
