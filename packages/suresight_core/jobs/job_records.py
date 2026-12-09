"""Validated worker-job records returned from Postgres."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import cast
from uuid import UUID


@dataclass(frozen=True, slots=True)
class WorkerJob:
    """Fields needed by a worker to process one claimed durable job."""

    id: int
    home_id: UUID | None
    kind: str
    payload: Mapping[str, object]
    attempts: int
    max_attempts: int
    request_id: str
    parent_job_id: int | None
    pending_children: int


def worker_job_from_row(row: tuple[object, ...]) -> WorkerJob:
    """Validate one selected row and construct its domain record."""
    if not isinstance(row[3], dict):
        raise RuntimeError("Postgres returned an invalid worker job payload")
    return WorkerJob(
        id=_required_int(row[0], "id"),
        home_id=_optional_uuid(row[1], "home_id"),
        kind=_required_str(row[2], "kind"),
        payload=cast(dict[str, object], row[3]),
        attempts=_required_int(row[4], "attempts"),
        max_attempts=_required_int(row[5], "max_attempts"),
        request_id=_required_str(row[6], "request_id"),
        parent_job_id=_optional_int(row[7], "parent_job_id"),
        pending_children=_required_int(row[8], "pending_children"),
    )


def _required_int(value: object, field_name: str) -> int:
    """Require an integer returned by Postgres."""
    if not isinstance(value, int):
        raise RuntimeError(f"Postgres returned an invalid {field_name} value")
    return value


def _optional_int(value: object, field_name: str) -> int | None:
    """Require an optional integer returned by Postgres."""
    if value is None:
        return None
    return _required_int(value, field_name)


def _required_str(value: object, field_name: str) -> str:
    """Require a string returned by Postgres."""
    if not isinstance(value, str):
        raise RuntimeError(f"Postgres returned an invalid {field_name} value")
    return value


def _optional_uuid(value: object, field_name: str) -> UUID | None:
    """Require an optional UUID returned by Postgres."""
    if value is None:
        return None
    if not isinstance(value, UUID):
        raise RuntimeError(f"Postgres returned an invalid {field_name} value")
    return value
