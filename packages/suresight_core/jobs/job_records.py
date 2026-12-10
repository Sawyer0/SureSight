"""Validated worker-job records returned from Postgres."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import cast
from uuid import UUID

_TRACEPARENT_PATTERN = re.compile(r"^00-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})$")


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
    traceparent: str | None = None


def worker_job_from_row(row: Mapping[str, object]) -> WorkerJob:
    """Validate one named worker-job record returned as a JSON object."""
    if not isinstance(row.get("payload"), dict):
        raise RuntimeError("Postgres returned an invalid worker job payload")
    return WorkerJob(
        id=_required_int(row.get("id"), "id"),
        home_id=_optional_uuid(row.get("home_id"), "home_id"),
        kind=_required_str(row.get("kind"), "kind"),
        payload=cast(dict[str, object], row["payload"]),
        attempts=_required_int(row.get("attempts"), "attempts"),
        max_attempts=_required_int(row.get("max_attempts"), "max_attempts"),
        request_id=_required_str(row.get("request_id"), "request_id"),
        parent_job_id=_optional_int(row.get("parent_job_id"), "parent_job_id"),
        pending_children=_required_int(row.get("pending_children"), "pending_children"),
        traceparent=_optional_str(row.get("traceparent"), "traceparent"),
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


def _optional_str(value: object, field_name: str) -> str | None:
    """Require an optional string returned by Postgres."""
    if value is None:
        return None
    selected = _required_str(value, field_name)
    if field_name == "traceparent":
        matched = _TRACEPARENT_PATTERN.fullmatch(selected)
        if matched is None or int(matched.group(1), 16) == 0 or int(matched.group(2), 16) == 0:
            raise RuntimeError("Postgres returned an invalid traceparent value")
    return selected


def _optional_uuid(value: object, field_name: str) -> UUID | None:
    """Require an optional UUID returned by Postgres."""
    if value is None:
        return None
    if isinstance(value, str):
        try:
            return UUID(value)
        except ValueError as error:
            raise RuntimeError(f"Postgres returned an invalid {field_name} value") from error
    if not isinstance(value, UUID):
        raise RuntimeError(f"Postgres returned an invalid {field_name} value")
    return value
