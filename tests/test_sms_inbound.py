"""Real-Postgres coverage for signed inbound SMS confirmations."""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg import connect
from psycopg.types.json import Jsonb
from pydantic import SecretStr
from services.api.confirmations import ConfirmationAction
from services.api.routes.sms import register_sms_routes
from services.api.settings import Settings

from database_settings import DatabaseSettings
from support_keys import SureSightTestKeys
from suresight_core.changes.confirmation_types import PendingConfirmation
from suresight_core.changes.contracts import ValidatedChange, canonical_batch_hash
from suresight_core.jobs.ids import require_ulid


class ResumeRecorder:
    """Capture confirmation resume dispatches without a live agent service."""

    def __init__(self) -> None:
        self.requests: list[tuple[UUID, ConfirmationAction, bool, str | None]] = []

    def resume(
        self,
        confirmation: PendingConfirmation,
        action: ConfirmationAction,
        request_id: str | None = None,
    ) -> None:
        self.requests.append(
            (confirmation.id, action, confirmation.actor_is_person_at_home, request_id)
        )


class ReplyRecorder:
    """Capture outbound disambiguation messages without sending external SMS."""

    def __init__(self) -> None:
        self.messages: list[tuple[str, str]] = []

    def send_text(self, phone_e164: str, body: str) -> object:
        self.messages.append((phone_e164, body))
        return type("Receipt", (), {"state": "sent"})()


@pytest.fixture
def sms_confirmation() -> Iterator[tuple[UUID, UUID, str]]:
    user_id, home_id, member_id, confirmation_id = uuid4(), uuid4(), uuid4(), uuid4()
    now = datetime.now(UTC)
    phone = "+12025550139"
    change = ValidatedChange(
        "set_away",
        {"until": (now + timedelta(hours=3)).isoformat(), "note": "Trip"},
    )
    with connect(DatabaseSettings.load().database_url) as connection:
        connection.execute(
            "INSERT INTO app.users (id, phone_e164, phone_verified_at) VALUES (%s, %s, %s)",
            (user_id, phone, now),
        )
        connection.execute(
            "INSERT INTO app.homes (id, holder_user_id, name) VALUES (%s, %s, 'SMS confirmation')",
            (home_id, user_id),
        )
        connection.execute(
            """INSERT INTO app.members
               (id, home_id, user_id, short_ref, display_name, role, invite_status)
               VALUES (%s, %s, %s, %s, 'SMS Holder', 'holder', 'accepted')""",
            (member_id, home_id, user_id, f"sms-{member_id}"),
        )
        connection.execute(
            """INSERT INTO app.pending_confirmations (
                   id, home_id, actor_member_id, actor_user_id, actor_role,
                   actor_can_look_in, actor_is_person_at_home, elicitation_id, langgraph_thread_id,
                   approval_mode, channel,
                   required_approver_ids, approved_by_ids, changes, batch_hash,
                   status, expires_at
               ) VALUES (
                   %s, %s, %s, %s, 'holder', FALSE, FALSE, %s, %s, 'caller_only', 'sms',
                   %s, ARRAY[]::uuid[], %s, %s, 'pending', %s
               )""",
            (
                confirmation_id,
                home_id,
                member_id,
                user_id,
                f"sms-confirm-{confirmation_id}",
                f"sms-thread-{confirmation_id}",
                [member_id],
                Jsonb([change.as_json()]),
                canonical_batch_hash((change,)),
                now + timedelta(minutes=15),
            ),
        )
    yield confirmation_id, user_id, phone
    with connect(DatabaseSettings.load().database_url) as connection:
        connection.execute("DELETE FROM app.homes WHERE id = %s", (home_id,))
        connection.execute("DELETE FROM app.users WHERE id = %s", (user_id,))


def _client(
    *,
    signing_key: SecretStr,
    enabled: bool,
    recorder: ResumeRecorder | None = None,
    reply_sender: ReplyRecorder | None = None,
) -> TestClient:
    settings = Settings(
        database_url=DatabaseSettings.load().database_url,
        app_alembic_head="020_camera_consent_read_access",
        app_origin="https://app.example.test" if reply_sender is not None else None,
        sms_inbound_enabled=enabled,
        sms_inbound_signing_key=signing_key,
    )
    app = FastAPI()
    register_sms_routes(app, settings, recorder, reply_sender)
    return TestClient(app)


def _signed_body(
    message_id: str, phone: str, text: str, signing_key: SecretStr
) -> tuple[bytes, str]:
    body = json.dumps(
        {"message_id": message_id, "from_phone": phone, "text": text},
        separators=(",", ":"),
    ).encode("utf-8")
    signature = hmac.new(signing_key.get_secret_value().encode(), body, hashlib.sha256).hexdigest()
    return body, f"sha256={signature}"


def test_inbound_sms_feature_flag_and_signature_fail_closed(
    suresight_test_keys: SureSightTestKeys,
) -> None:
    signing_key = suresight_test_keys.secret("sms-inbound-signature")
    disabled = _client(enabled=False, signing_key=signing_key)
    assert disabled.post("/sms/inbound", content=b"{}").status_code == 503

    enabled = _client(enabled=True, signing_key=signing_key)
    body, _ = _signed_body("message-signature-check", "+12025550139", "yes", signing_key)
    invalid = enabled.post(
        "/sms/inbound", content=body, headers={"X-SureSight-SMS-Signature": "sha256=invalid"}
    )
    assert invalid.status_code == 401


def test_inbound_sms_records_approval_once_and_rejects_duplicate_message(
    sms_confirmation: tuple[UUID, UUID, str],
    suresight_test_keys: SureSightTestKeys,
) -> None:
    confirmation_id, user_id, phone = sms_confirmation
    message_id = f"message-{uuid4()}"
    recorder = ResumeRecorder()
    signing_key = suresight_test_keys.secret("sms-inbound-signature")
    client = _client(enabled=True, recorder=recorder, signing_key=signing_key)
    body, signature = _signed_body(message_id, phone, "YES", signing_key)
    headers = {"X-SureSight-SMS-Signature": signature}

    accepted = client.post("/sms/inbound", content=body, headers=headers)
    duplicate = client.post("/sms/inbound", content=body, headers=headers)

    assert accepted.status_code == 202
    assert accepted.json() == {"status": "queued"}
    assert duplicate.status_code == 202
    assert duplicate.json() == {"status": "duplicate"}
    assert len(recorder.requests) == 1
    assert recorder.requests[0][0] == confirmation_id
    assert recorder.requests[0][1] == "accept"
    assert recorder.requests[0][2] is False
    assert isinstance(recorder.requests[0][3], str)
    assert require_ulid(recorder.requests[0][3]) == recorder.requests[0][3]
    with connect(DatabaseSettings.load().database_url) as connection:
        assert connection.execute(
            "SELECT status FROM app.pending_confirmations WHERE id = %s", (confirmation_id,)
        ).fetchone() == ("approved",)
        assert connection.execute(
            """SELECT event.member_id = member.id, event.normalized_action, event.result
               FROM app.sms_inbound_events event
               JOIN app.members member ON member.id = event.member_id
               WHERE event.provider_message_id = %s AND member.user_id = %s""",
            (message_id, user_id),
        ).fetchone() == (True, "accept", "queued")


def test_multiple_pending_sms_requests_reply_with_confirmation_links(
    sms_confirmation: tuple[UUID, UUID, str],
    suresight_test_keys: SureSightTestKeys,
) -> None:
    confirmation_id, _, phone = sms_confirmation
    other_confirmation_id = uuid4()
    now = datetime.now(UTC)
    other_change = ValidatedChange(
        "set_away",
        {"until": (now + timedelta(hours=4)).isoformat(), "note": "Another trip"},
    )
    with connect(DatabaseSettings.load().database_url) as connection:
        connection.execute(
            """INSERT INTO app.pending_confirmations (
                   id, home_id, actor_member_id, actor_user_id, actor_role,
                   actor_can_look_in, actor_is_person_at_home, elicitation_id, langgraph_thread_id,
                   approval_mode, channel, required_approver_ids, approved_by_ids,
                   changes, batch_hash, status, expires_at
               )
               SELECT %s, home_id, actor_member_id, actor_user_id, actor_role,
                      actor_can_look_in, actor_is_person_at_home, %s, %s, approval_mode, channel,
                      required_approver_ids, approved_by_ids, %s, %s,
                      status, expires_at
               FROM app.pending_confirmations WHERE id = %s""",
            (
                other_confirmation_id,
                f"sms-confirm-{other_confirmation_id}",
                f"sms-thread-{other_confirmation_id}",
                Jsonb([other_change.as_json()]),
                canonical_batch_hash((other_change,)),
                confirmation_id,
            ),
        )
    sender, message_id = ReplyRecorder(), f"message-{uuid4()}"
    signing_key = suresight_test_keys.secret("sms-inbound-signature")
    client = _client(enabled=True, reply_sender=sender, signing_key=signing_key)
    body, signature = _signed_body(message_id, phone, "yes", signing_key)

    response = client.post(
        "/sms/inbound", content=body, headers={"X-SureSight-SMS-Signature": signature}
    )

    assert response.status_code == 202
    assert response.json() == {"status": "multiple_pending"}
    assert len(sender.messages) == 1
    sent_phone, sent_body = sender.messages[0]
    assert sent_phone == phone
    assert f"https://app.example.test/confirm/{confirmation_id}" in sent_body
    assert f"https://app.example.test/confirm/{other_confirmation_id}" in sent_body
    with connect(DatabaseSettings.load().database_url) as connection:
        assert connection.execute(
            "SELECT result FROM app.sms_inbound_events WHERE provider_message_id = %s",
            (message_id,),
        ).fetchone() == ("ignored",)
