"""Deliver durable confirmation resumes to the private agent endpoint."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Literal
from urllib.error import URLError
from urllib.request import Request, urlopen
from uuid import UUID

from psycopg import Connection
from services.worker.settings import Settings

from suresight_core.domain.errors import SureSightError
from suresight_core.jobs.job_records import WorkerJob
from suresight_core.telemetry import internal_trace_headers

ResumeAction = Literal["accept", "decline", "cancel"]


def dispatch_confirmation_resume(
    connection: Connection[tuple[object, ...]], job: WorkerJob, settings: Settings
) -> dict[str, object]:
    """Resume only the exact persisted confirmation represented by this job."""
    confirmation_id = _payload_uuid(job.payload, "confirmation_id")
    thread_id = _payload_string(job.payload, "thread_id")
    action = _payload_action(job.payload)
    if job.home_id is None:
        raise ValueError("Confirmation resume job has no home scope")

    row = connection.execute(
        """SELECT id, home_id, actor_member_id, actor_user_id, actor_role,
                  actor_can_look_in, actor_is_person_at_home, elicitation_id,
                  langgraph_thread_id, channel, status
           FROM app.pending_confirmations WHERE id = %s FOR SHARE""",
        (confirmation_id,),
    ).fetchone()
    if row is None:
        raise SureSightError("NOT_FOUND", "The confirmation resume target was not found")
    (
        stored_id,
        home_id,
        member_id,
        user_id,
        role,
        can_look_in,
        is_person_at_home,
        elicitation_id,
        stored_thread_id,
        channel,
        status,
    ) = row
    if (
        stored_id != confirmation_id
        or home_id != job.home_id
        or not isinstance(member_id, UUID)
        or not isinstance(user_id, UUID)
        or role != "holder"
        or type(can_look_in) is not bool
        or type(is_person_at_home) is not bool
        or not isinstance(elicitation_id, str)
        or stored_thread_id != thread_id
        or not isinstance(channel, str)
        or channel not in {"app", "alexa"}
        or not isinstance(status, str)
        or status not in _ALLOWED_STATUSES[action]
    ):
        raise SureSightError("CONFLICT", "The confirmation resume job no longer matches its record")
    if settings.agent_internal_url is None or settings.agent_internal_token is None:
        raise SureSightError("NOT_CONFIGURED", "Worker agent resume settings are required")

    payload: dict[str, object] = {
        "confirmation_id": str(confirmation_id),
        "action": action,
        "status": status,
        "thread_id": thread_id,
        "elicitation_id": elicitation_id,
        "user_id": str(user_id),
        "member_id": str(member_id),
        "home_id": str(home_id),
        "role": role,
        "is_person_at_home": is_person_at_home,
        "can_look_in": can_look_in,
        "channel": channel,
        "request_id": job.request_id,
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
                raise SureSightError("AGENT_RESUME_FAILED", "Agent rejected the resume job")
    except (URLError, TimeoutError) as error:
        raise SureSightError("AGENT_RESUME_FAILED", "Agent resume delivery failed") from error
    return {"status": "resumed", "confirmation_id": str(confirmation_id), "action": action}


_ALLOWED_STATUSES: dict[ResumeAction, frozenset[str]] = {
    "accept": frozenset({"approved", "applied"}),
    "decline": frozenset({"declined"}),
    "cancel": frozenset({"expired", "superseded"}),
}


def _payload_uuid(payload: Mapping[str, object], field: str) -> UUID:
    value = payload.get(field)
    if not isinstance(value, str):
        raise ValueError(f"Confirmation resume payload has no {field}")
    try:
        return UUID(value)
    except ValueError as error:
        raise ValueError(f"Confirmation resume payload has an invalid {field}") from error


def _payload_string(payload: Mapping[str, object], field: str) -> str:
    value = payload.get(field)
    if not isinstance(value, str) or not value:
        raise ValueError(f"Confirmation resume payload has no {field}")
    return value


def _payload_action(payload: Mapping[str, object]) -> ResumeAction:
    value = payload.get("action")
    if not isinstance(value, str) or value not in _ALLOWED_STATUSES:
        raise ValueError("Confirmation resume payload has an invalid action")
    return value
