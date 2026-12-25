"""Durably retry Ring Appstore integration completion after local linking."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Literal
from uuid import UUID

from opentelemetry import trace

from suresight_core.db.worker_connections import connect_worker_database
from suresight_core.domain.errors import SureSightError
from suresight_core.jobs.job_records import WorkerJob
from suresight_core.jobs.worker_jobs import (
    claim_worker_job,
    complete_worker_job,
    fail_worker_job,
    update_worker_job_payload,
)
from suresight_core.ring.client import RingClient
from suresight_core.ring.settings import RingSettings
from suresight_core.ring.tokens import get_ring_token
from suresight_core.telemetry import record_redacted_exception, worker_job_span

logger = logging.getLogger(__name__)
CompletionAttempt = Literal["completed", "pending"]


def process_ring_integration_completion(
    database_url: str,
    ring_settings: RingSettings,
    worker_id: str,
    now: datetime,
    *,
    job_id: int | None = None,
    observe_refresh_failure: Callable[[], None] | None = None,
) -> CompletionAttempt | None:
    """Claim one durable job and resume Ring POST/PATCH under its worker lease."""
    with connect_worker_database(database_url) as connection:
        job = claim_worker_job(
            connection,
            worker_id,
            now,
            kind="ring_integration_completion",
            job_id=job_id,
        )
    if job is None:
        return None if job_id is None else "pending"
    with worker_job_span(
        job.request_id,
        job.traceparent,
        delayed=False,
        operation="worker.ring_integration_completion",
        job_kind=job.kind,
    ) as job_span:
        try:
            link_id = _ring_link_id(job)
            account_identifier, nonce, ring_posted = _completion_inputs(job)
            client = RingClient(
                ring_settings,
                link_id,
                lambda requested_id: _provide_ring_auth(
                    database_url,
                    ring_settings,
                    requested_id,
                    job.request_id,
                    observe_refresh_failure,
                ),
            )
            if not ring_posted:
                client.request_json(
                    "POST",
                    "/v1/accounts/me/app-integrations",
                    payload={"account_identifier": account_identifier, "nonce": nonce},
                )
                next_payload = dict(job.payload)
                next_payload["ring_posted"] = True
                with connect_worker_database(database_url) as connection:
                    if not update_worker_job_payload(
                        connection, job.id, worker_id, next_payload, now
                    ):
                        raise RuntimeError("Ring integration completion lease was lost")
            client.request_json(
                "PATCH",
                "/v1/accounts/me/app-integrations",
                payload={"status": "completed"},
            )
            with connect_worker_database(database_url) as connection:
                if not complete_worker_job(
                    connection,
                    job.id,
                    worker_id,
                    {"integration_status": "completed"},
                    now,
                ):
                    raise RuntimeError("Ring integration completion lease was lost")
            return "completed"
        except Exception as error:
            record_redacted_exception(job_span, error)
            job_span.set_status(trace.Status(trace.StatusCode.ERROR))
            logger.exception(
                "worker_ring_integration_completion_failed",
                extra={"job_id": job.id, "event": "worker_ring_integration_completion_failed"},
            )
            if isinstance(error, RuntimeError):
                raise
            with connect_worker_database(database_url) as connection:
                fail_worker_job(
                    connection,
                    job.id,
                    worker_id,
                    error.code
                    if isinstance(error, SureSightError)
                    else "ring_integration_completion_failed",
                    now,
                )
            return "pending"


def _ring_link_id(job: WorkerJob) -> UUID:
    """Read the persisted Ring link identity from the job payload."""
    payload: Mapping[str, object] = job.payload
    raw_link_id = payload.get("ring_link_id")
    if not isinstance(raw_link_id, str):
        raise ValueError("Ring integration completion job has no link ID")
    try:
        return UUID(raw_link_id)
    except ValueError as error:
        raise ValueError("Ring integration completion job has an invalid link ID") from error


def _completion_inputs(job: WorkerJob) -> tuple[str, str, bool]:
    """Validate the non-secret Ring confirmation fields persisted with the claim."""
    payload: Mapping[str, object] = job.payload
    account_identifier = payload.get("account_identifier")
    nonce = payload.get("nonce")
    ring_posted = payload.get("ring_posted")
    if not isinstance(account_identifier, str) or not account_identifier:
        raise ValueError("Ring integration completion job has no account identifier")
    if not isinstance(nonce, str) or not nonce:
        raise ValueError("Ring integration completion job has no nonce")
    if not isinstance(ring_posted, bool):
        raise ValueError("Ring integration completion job has invalid POST progress")
    return account_identifier, nonce, ring_posted


def _provide_ring_auth(
    database_url: str,
    ring_settings: RingSettings,
    link_id: UUID,
    request_id: str,
    observe_refresh_failure: Callable[[], None] | None,
) -> str:
    """Refresh and retrieve one Ring access token through the shared lock path."""
    with connect_worker_database(database_url) as connection:
        return get_ring_token(
            connection,
            link_id,
            ring_settings,
            request_id,
            observe_refresh_failure=observe_refresh_failure,
        )
