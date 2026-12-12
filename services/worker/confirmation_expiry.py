"""Durable pending-confirmation expiry sweep for the worker service."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from time import perf_counter
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from services.worker.settings import Settings
from services.worker.supervision import LoopHealth

from suresight_core.changes.confirmation_expiry import expire_pending_confirmations
from suresight_core.changes.confirmation_types import PendingConfirmation
from suresight_core.db.worker_connections import connect_worker_database
from suresight_core.domain.errors import SureSightError
from suresight_core.ring.oauth import delete_expired_unclaimed_ring_tokens
from suresight_core.telemetry import create_histogram, internal_trace_headers

logger = logging.getLogger(__name__)
_SWEEP_DURATION = create_histogram("confirmation_expiry_sweep_duration", unit="s")
_oldest_expired_pending_expires_at: datetime | None = None
_OLDEST_EXPIRED_PENDING_AGE_LOCK = threading.Lock()


def oldest_expired_pending_age_seconds(now: datetime | None = None) -> float | None:
    """Return the age of the oldest pending confirmation past its expiry."""
    with _OLDEST_EXPIRED_PENDING_AGE_LOCK:
        expires_at = _oldest_expired_pending_expires_at
    if expires_at is None:
        return None
    measured_at = now or datetime.now(UTC)
    return max(0.0, (measured_at - expires_at).total_seconds())


class Clock(Protocol):
    """Supply the current UTC instant to the expiry loop."""

    def now(self) -> datetime:
        """Return the current UTC instant."""
        ...


class SystemClock:
    """Read the system UTC clock for production expiry sweeps."""

    def now(self) -> datetime:
        """Return the current UTC instant."""
        return datetime.now(UTC)


ResumeRequest = Callable[[Settings, PendingConfirmation], None]
ExpirySweep = Callable[[Settings, datetime], int]


def _resume_expired_confirmation(settings: Settings, confirmation: PendingConfirmation) -> None:
    """Request cancellation of an expired open agent thread over the private network."""
    if confirmation.langgraph_thread_id is None:
        return
    with connect_worker_database(settings.database_url) as connection:
        row = connection.execute(
            """SELECT is_person_at_home FROM app.members
               WHERE id = %s AND home_id = %s AND user_id = %s
                 AND invite_status = 'accepted'""",
            (confirmation.actor_member_id, confirmation.home_id, confirmation.actor_user_id),
        ).fetchone()
    if row is None or type(row[0]) is not bool:
        raise RuntimeError("Expired confirmation member has no active resident status")
    payload = {
        "confirmation_id": str(confirmation.id),
        "action": "cancel",
        "status": confirmation.status,
        "thread_id": confirmation.langgraph_thread_id,
        "elicitation_id": confirmation.elicitation_id,
        "user_id": str(confirmation.actor_user_id),
        "member_id": str(confirmation.actor_member_id),
        "home_id": str(confirmation.home_id),
        "role": confirmation.actor_role,
        "is_person_at_home": row[0],
        "can_look_in": confirmation.actor_can_look_in,
        "channel": confirmation.channel,
    }
    request = Request(
        f"{settings.agent_internal_url.rstrip('/')}/internal/resume",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "X-SureSight-Agent-Token": settings.agent_internal_token.get_secret_value(),
            **internal_trace_headers(),
        },
        method="POST",
    )
    try:
        with urlopen(request, timeout=5.0) as response:
            if response.status < 200 or response.status >= 300:
                raise SureSightError(
                    "AGENT_RESUME_FAILED", "Agent rejected an expired confirmation resume"
                )
    except (HTTPError, URLError, TimeoutError) as error:
        raise SureSightError(
            "AGENT_RESUME_FAILED", "Agent resume request failed for an expired confirmation"
        ) from error


def sweep_expired_confirmations(
    settings: Settings,
    now: datetime,
    *,
    resume: ResumeRequest = _resume_expired_confirmation,
) -> int:
    """Expire a bounded batch of confirmations in the application database."""
    global _oldest_expired_pending_expires_at
    with connect_worker_database(settings.database_url) as connection:
        expired = expire_pending_confirmations(
            connection,
            now,
            limit=settings.confirmation_expiry_batch_size,
        )
        age_row = connection.execute(
            """SELECT min(expires_at)
               FROM app.pending_confirmations
               WHERE status = 'pending' AND expires_at <= %s""",
            (now,),
        ).fetchone()
        if age_row is None:
            raise RuntimeError("Postgres did not return the oldest confirmation expiry age")
        expiry_value = age_row[0]
        if expiry_value is not None and not isinstance(expiry_value, datetime):
            raise RuntimeError("Postgres returned an invalid confirmation expiry timestamp")
        with _OLDEST_EXPIRED_PENDING_AGE_LOCK:
            _oldest_expired_pending_expires_at = expiry_value
        deleted_ring_tokens = delete_expired_unclaimed_ring_tokens(connection, now)
    if deleted_ring_tokens:
        logger.info(
            "worker_unclaimed_ring_tokens_expired",
            extra={
                "event": "worker_unclaimed_ring_tokens_expired",
                "count": deleted_ring_tokens,
            },
        )
    for confirmation in expired:
        try:
            resume(settings, confirmation)
        except (SureSightError, ValueError):
            logger.exception(
                "worker_confirmation_resume_request_failed",
                extra={"confirmation_id": str(confirmation.id)},
            )
    return len(expired)


async def run_confirmation_expiry_loop(
    settings: Settings,
    *,
    clock: Clock | None = None,
    sweep: ExpirySweep = sweep_expired_confirmations,
    stop: asyncio.Event,
    health: LoopHealth | None = None,
) -> None:
    """Poll pending approvals and persist expiry transitions until shutdown."""
    current_clock = clock or SystemClock()
    while not stop.is_set():
        if health is not None:
            health.heartbeat()
        retry_delay = settings.confirmation_expiry_interval_seconds
        started_at = perf_counter()
        try:
            expired_count = await asyncio.to_thread(sweep, settings, current_clock.now())
            if health is not None:
                health.succeeded()
            if expired_count:
                logger.info(
                    "worker_confirmation_expiry_sweep_completed",
                    extra={
                        "event": "worker_confirmation_expiry_sweep_completed",
                        "count": expired_count,
                    },
                )
        except RuntimeError:
            raise
        except Exception:
            logger.exception(
                "worker_confirmation_expiry_sweep_failed",
                extra={"event": "worker_confirmation_expiry_sweep_failed"},
            )
            if health is not None:
                retry_delay = health.failed()
        finally:
            _SWEEP_DURATION.record(perf_counter() - started_at, {"service_name": "worker"})
        try:
            await asyncio.wait_for(stop.wait(), timeout=retry_delay)
        except TimeoutError:
            continue
