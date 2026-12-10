"""Tests for OpenSpec distributed-tracing-and-telemetry worker-job records."""

from uuid import UUID

import pytest

from suresight_core.jobs.job_records import worker_job_from_row


def test_worker_job_from_named_record_includes_nullable_traceparent() -> None:
    job = worker_job_from_row(
        {
            "id": 4,
            "home_id": UUID("00000000-0000-4000-8000-000000000001"),
            "kind": "check_in_due",
            "payload": {"value": True},
            "attempts": 1,
            "max_attempts": 3,
            "request_id": "01ARZ3NDEKTSV4RRFFQ69G5FAV",
            "parent_job_id": None,
            "pending_children": 0,
            "traceparent": None,
        }
    )

    assert job.traceparent is None
    assert job.payload == {"value": True}


def test_worker_job_from_named_record_rejects_invalid_traceparent() -> None:
    with pytest.raises(RuntimeError, match="traceparent"):
        worker_job_from_row(
            {
                "id": 4,
                "home_id": None,
                "kind": "check_in_due",
                "payload": {},
                "attempts": 1,
                "max_attempts": 3,
                "request_id": "01ARZ3NDEKTSV4RRFFQ69G5FAV",
                "parent_job_id": None,
                "pending_children": 0,
                "traceparent": 7,
            }
        )
