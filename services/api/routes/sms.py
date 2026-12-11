"""Feature-flagged, signed inbound SMS confirmation replies."""

from __future__ import annotations

import hashlib
import hmac
import logging
from datetime import UTC, datetime
from typing import Literal, Protocol
from uuid import UUID

from fastapi import FastAPI, HTTPException, Request
from psycopg import Connection, connect
from pydantic import BaseModel, ConfigDict, Field
from services.api.confirmations import (
    AgentResumeError,
    ConfirmationResumeClient,
    HttpConfirmationResumeClient,
    enqueue_change_applied,
    verify_confirmation_actor,
)
from services.api.settings import Settings

from suresight_core.changes.application import apply_confirmed_changes
from suresight_core.changes.confirmation_types import (
    ConfirmationAction,
    PendingConfirmation,
)
from suresight_core.changes.confirmations import (
    lock_pending_confirmation,
    record_confirmation_response,
)
from suresight_core.jobs.ids import new_ulid

logger = logging.getLogger(__name__)
SmsAction = Literal["accept", "decline"]


class SmsReplySender(Protocol):
    """Send a transactional text to a verified inbound number."""

    def send_text(self, phone_e164: str, body: str) -> object: ...


class InboundSms(BaseModel):
    """Minimal provider event accepted after raw-body signature verification."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    message_id: str = Field(min_length=1, max_length=200)
    from_phone: str = Field(pattern=r"^\+[1-9][0-9]{7,14}$")
    text: str = Field(min_length=1, max_length=1600)


def register_sms_routes(
    app: FastAPI,
    settings: Settings,
    resume_client: ConfirmationResumeClient | None = None,
    reply_sender: SmsReplySender | None = None,
) -> None:
    """Register an inbound provider webhook that stays disabled until configured."""

    @app.post("/sms/inbound", status_code=202)
    async def inbound_sms(request: Request) -> dict[str, str]:
        if not settings.sms_inbound_enabled:
            raise HTTPException(status_code=503, detail="Inbound SMS is not enabled")
        signing_key = settings.sms_inbound_signing_key
        if signing_key is None or len(signing_key.get_secret_value().encode("utf-8")) < 32:
            raise HTTPException(
                status_code=503, detail="Inbound SMS verification is not configured"
            )
        raw_body = await request.body()
        _verify_signature(
            raw_body,
            request.headers.get("X-SureSight-SMS-Signature"),
            signing_key.get_secret_value().encode("utf-8"),
        )
        try:
            body = InboundSms.model_validate_json(raw_body)
        except ValueError as error:
            raise HTTPException(status_code=400, detail="Inbound SMS payload is invalid") from error
        action = _sms_action(body.text)
        now, request_id = datetime.now(UTC), new_ulid()
        active_resume_client = resume_client
        try:
            result, resume, confirmation_ids = _apply_sms_reply(
                settings, body, action, now, request_id
            )
        except HTTPException:
            raise
        if resume is not None:
            try:
                if active_resume_client is None:
                    active_resume_client = HttpConfirmationResumeClient(settings)
                active_resume_client.resume(resume[0], resume[1], request_id)
            except (AgentResumeError, ValueError):
                logger.exception("sms_confirmation_resume_failed")
                raise HTTPException(
                    status_code=503,
                    detail="Reply was recorded; confirmation resume is queued for retry",
                ) from None
        if confirmation_ids:
            _send_confirmation_links(
                reply_sender, settings.app_origin, body.from_phone, confirmation_ids
            )
        return {"status": result}


def _verify_signature(raw_body: bytes, header: str | None, key: bytes) -> None:
    if not header or not header.startswith("sha256="):
        raise HTTPException(status_code=401, detail="Inbound SMS signature is invalid")
    supplied = header.removeprefix("sha256=")
    expected = hmac.new(key, raw_body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(supplied, expected):
        raise HTTPException(status_code=401, detail="Inbound SMS signature is invalid")


def _sms_action(text: str) -> SmsAction | None:
    normalized = text.strip().casefold()
    if normalized in {"yes", "y", "approve", "accept"}:
        return "accept"
    if normalized in {"no", "n", "decline", "reject"}:
        return "decline"
    return None


def _apply_sms_reply(
    settings: Settings,
    body: InboundSms,
    action: SmsAction | None,
    now: datetime,
    request_id: str,
) -> tuple[str, tuple[PendingConfirmation, ConfirmationAction] | None, tuple[UUID, ...]]:
    with (
        connect(settings.database_url, autocommit=True, prepare_threshold=None) as conn,
        conn.transaction(),
    ):
        inserted = conn.execute(
            """INSERT INTO app.sms_inbound_events
               (provider_message_id, request_id, normalized_action, result, received_at)
               VALUES (%s, %s, %s, 'ignored', %s)
               ON CONFLICT (provider_message_id) DO NOTHING
               RETURNING provider_message_id""",
            (body.message_id, request_id, action, now),
        ).fetchone()
        if inserted is None:
            return "duplicate", None, ()
        if action is None:
            return "ignored", None, ()
        rows = _pending_sms_confirmations(conn, body.from_phone, now)
        if not rows:
            return "ignored", None, ()
        if len(rows) > 1:
            return "multiple_pending", None, tuple(confirmation_id for _, confirmation_id in rows)
        member_id, confirmation_id = rows[0]
        confirmation = lock_pending_confirmation(conn, confirmation_id)
        transition = record_confirmation_response(
            conn,
            confirmation_id=confirmation_id,
            member_id=member_id,
            action=action,
            now=now,
        )
        confirmation = transition.confirmation
        resume: tuple[PendingConfirmation, ConfirmationAction] | None = None
        result = "queued"
        if transition.ready_to_apply:
            verify_confirmation_actor(conn, confirmation)
            apply_confirmed_changes(
                conn,
                confirmation,
                now,
                request_id=request_id,
                app_env=settings.app_env,
                staging_override=settings.billing_staging_override,
            )
            enqueue_change_applied(conn, confirmation, now, request_id=request_id)
            result = "applied"
        elif confirmation.approval_mode == "caller_only" and transition.changed:
            resume = (confirmation, action)
        conn.execute(
            """UPDATE app.sms_inbound_events SET member_id = %s,
               normalized_action = %s, result = %s WHERE provider_message_id = %s""",
            (member_id, action, result, body.message_id),
        )
        return result, resume, ()


def _send_confirmation_links(
    sender: SmsReplySender | None,
    app_origin: str | None,
    phone: str,
    confirmation_ids: tuple[UUID, ...],
) -> None:
    if sender is None:
        logger.warning(
            "sms_confirmation_disambiguation_skipped", extra={"reason": "sms_unconfigured"}
        )
        return
    if app_origin is None:
        logger.error(
            "sms_confirmation_disambiguation_skipped", extra={"reason": "app_origin_unconfigured"}
        )
        return
    links = [
        f"{app_origin.rstrip('/')}/confirm/{confirmation_id}"
        for confirmation_id in confirmation_ids
    ]
    chunks: list[str] = []
    current = "You have multiple pending SureSight requests. Review each link:"
    for link in links:
        candidate = f"{current} {link}"
        if len(candidate) > 1500:
            chunks.append(current)
            current = f"More pending requests: {link}"
        else:
            current = candidate
    chunks.append(current)
    for message in chunks:
        receipt = sender.send_text(phone, message)
        if getattr(receipt, "state", None) != "sent":
            logger.error(
                "sms_confirmation_disambiguation_failed",
                extra={"error_code": getattr(receipt, "error_code", "unknown")},
            )


def _pending_sms_confirmations(
    conn: Connection[tuple[object, ...]], phone: str, now: datetime
) -> list[tuple[UUID, UUID]]:
    rows = conn.execute(
        """SELECT member.id, confirmation.id
           FROM app.users user_row
           JOIN app.members member ON member.user_id = user_row.id
           JOIN app.pending_confirmations confirmation
             ON confirmation.home_id = member.home_id
           WHERE user_row.phone_e164 = %s AND user_row.phone_verified_at IS NOT NULL
             AND member.invite_status = 'accepted'
             AND member.id = ANY(confirmation.required_approver_ids)
             AND confirmation.status = 'pending' AND confirmation.expires_at > %s
           ORDER BY confirmation.created_at DESC
           FOR UPDATE OF confirmation""",
        (phone, now),
    ).fetchall()
    result: list[tuple[UUID, UUID]] = []
    for row in rows:
        if isinstance(row[0], UUID) and isinstance(row[1], UUID):
            result.append((row[0], row[1]))
    return result
