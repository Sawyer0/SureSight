"""Real-Postgres tests for the trusted API confirmation boundary."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi import Request
from fastapi.testclient import TestClient
from psycopg import connect
from psycopg.types.json import Jsonb
from services.api.confirmations import ConfirmationAction
from services.api.main import create_app
from services.api.settings import Settings

from database_settings import DatabaseSettings
from suresight_core.changes.confirmation_types import PendingConfirmation
from suresight_core.changes.contracts import ValidatedChange, canonical_batch_hash
from suresight_core.jobs.ids import require_ulid


class ResumeRecorder:
    """Capture resume requests without replacing the real database path."""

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


@pytest.fixture
def approval_fixture() -> Iterator[tuple[UUID, UUID, tuple[UUID, ...], UUID]]:
    """Create caller and person-at-home approvals for media sharing."""
    user_ids = (uuid4(), uuid4())
    member_ids = (uuid4(), uuid4())
    home_id, confirmation_id = uuid4(), uuid4()
    now = datetime.now(UTC)
    change = ValidatedChange("set_media_sharing", {"photos": True, "clips": False})
    with connect(DatabaseSettings.load().database_url) as connection:
        for user_id in user_ids:
            connection.execute(
                "INSERT INTO app.users (id, display_name) VALUES (%s, 'Approver')", (user_id,)
            )
        connection.execute(
            "INSERT INTO app.homes (id, holder_user_id, name) VALUES (%s, %s, 'API approval')",
            (home_id, user_ids[0]),
        )
        for index, (user_id, member_id) in enumerate(zip(user_ids, member_ids, strict=True)):
            connection.execute(
                """
                INSERT INTO app.members (
                    id, home_id, user_id, short_ref, display_name, role,
                    is_person_at_home, invite_status
                ) VALUES (%s, %s, %s, %s, 'Approver', %s, %s, 'accepted')
                """,
                (
                    member_id,
                    home_id,
                    user_id,
                    f"api-member-{member_id}",
                    "holder" if index == 0 else "circle_member",
                    index != 0,
                ),
            )
        connection.execute(
            """
            INSERT INTO app.pending_confirmations (
                id, home_id, actor_member_id, actor_user_id, actor_role,
                actor_can_look_in, actor_is_person_at_home, elicitation_id,
                approval_mode, channel,
                required_approver_ids, approved_by_ids, changes, batch_hash,
                status, expires_at
            ) VALUES (
                %s, %s, %s, %s, 'holder', FALSE, FALSE, %s, 'multi_party', 'app',
                %s, %s, %s, %s, 'pending', %s
            )
            """,
            (
                confirmation_id,
                home_id,
                member_ids[0],
                user_ids[0],
                f"api-confirm-{confirmation_id}",
                list(member_ids),
                [member_ids[0]],
                Jsonb([change.as_json()]),
                canonical_batch_hash((change,)),
                now + timedelta(minutes=15),
            ),
        )
    yield home_id, confirmation_id, member_ids, user_ids[1]
    with connect(DatabaseSettings.load().database_url) as connection:
        connection.execute("SET ROLE suresight_migrator")
        connection.execute("DELETE FROM app.homes WHERE id = %s", (home_id,))
        connection.execute("RESET ROLE")
        connection.execute("DELETE FROM app.users WHERE id = ANY(%s)", (list(user_ids),))


@pytest.fixture
def caller_confirmation_fixture() -> Iterator[tuple[UUID, UUID]]:
    """Create one caller-only confirmation with a persisted LangGraph thread."""
    user_id, home_id, member_id, confirmation_id = uuid4(), uuid4(), uuid4(), uuid4()
    now = datetime.now(UTC)
    change = ValidatedChange(
        "set_away",
        {"until": (now + timedelta(hours=3)).isoformat(), "note": "Trip"},
    )
    with connect(DatabaseSettings.load().database_url) as connection:
        connection.execute("INSERT INTO app.users (id) VALUES (%s)", (user_id,))
        connection.execute(
            "INSERT INTO app.homes (id, holder_user_id, name) VALUES (%s, %s, 'Caller approval')",
            (home_id, user_id),
        )
        connection.execute(
            """
            INSERT INTO app.members (
                id, home_id, user_id, short_ref, display_name, role, invite_status
            ) VALUES (%s, %s, %s, %s, 'Caller', 'holder', 'accepted')
            """,
            (member_id, home_id, user_id, f"caller-{member_id}"),
        )
        connection.execute(
            """
            INSERT INTO app.pending_confirmations (
                id, home_id, actor_member_id, actor_user_id, actor_role,
                actor_can_look_in, actor_is_person_at_home, elicitation_id, langgraph_thread_id,
                approval_mode, channel, required_approver_ids, approved_by_ids,
                changes, batch_hash, status, expires_at
            ) VALUES (
                %s, %s, %s, %s, 'holder', FALSE, FALSE, %s, 'thread-caller-01',
                'caller_only', 'app', %s, ARRAY[]::uuid[], %s, %s, 'pending', %s
            )
            """,
            (
                confirmation_id,
                home_id,
                member_id,
                user_id,
                f"caller-confirm-{confirmation_id}",
                [member_id],
                Jsonb([change.as_json()]),
                canonical_batch_hash((change,)),
                now + timedelta(minutes=15),
            ),
        )
    yield confirmation_id, user_id
    with connect(DatabaseSettings.load().database_url) as connection:
        connection.execute("DELETE FROM app.homes WHERE id = %s", (home_id,))
        connection.execute("DELETE FROM app.users WHERE id = %s", (user_id,))


def _client(user_id: UUID | None, recorder: ResumeRecorder | None = None) -> TestClient:
    settings = Settings(
        database_url=DatabaseSettings.load().database_url,
        app_alembic_head="005_confirmation_notice",
    )
    app = create_app(settings, recorder)

    @app.middleware("http")
    async def trusted_test_principal(request: Request, call_next: object) -> object:
        if user_id is not None:
            request.state.user_id = str(user_id)
        return await call_next(request)  # type: ignore[operator]

    return TestClient(app)


def test_missing_principal_cannot_change_confirmation(
    approval_fixture: tuple[UUID, UUID, tuple[UUID, ...], UUID],
) -> None:
    _, confirmation_id, _, _ = approval_fixture
    response = _client(None).post(f"/confirm/{confirmation_id}", json={"action": "accept"})
    assert response.status_code == 401
    with connect(DatabaseSettings.load().database_url) as connection:
        assert connection.execute(
            "SELECT status FROM app.pending_confirmations WHERE id = %s", (confirmation_id,)
        ).fetchone() == ("pending",)


def test_confirmation_detail_is_limited_to_required_approvers(
    approval_fixture: tuple[UUID, UUID, tuple[UUID, ...], UUID],
) -> None:
    _, confirmation_id, _, user_id = approval_fixture
    response = _client(user_id).get(f"/confirm/{confirmation_id}")
    assert response.status_code == 200
    body = response.json()
    assert body["id"] == str(confirmation_id)
    assert body["status"] == "pending"
    assert body["summary"] == 'Set media sharing: {"clips": false, "photos": true}'
    assert body["requestedBy"] == "Approver"
    assert body["timezone"] == "America/New_York"
    assert _client(uuid4()).get(f"/confirm/{confirmation_id}").status_code == 404


def test_injected_settings_support_credentialed_web_cors() -> None:
    settings = Settings(
        database_url=DatabaseSettings.load().database_url,
        app_alembic_head="test-head",
        app_origin="https://web.example.test",
    )
    with TestClient(create_app(settings)) as client:
        response = client.options(
            "/home/status",
            headers={
                "Origin": "https://web.example.test",
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "content-type",
            },
        )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "https://web.example.test"
    assert response.headers["access-control-allow-credentials"] == "true"


def test_person_at_home_approval_applies_inside_transaction_and_notifies_caller(
    approval_fixture: tuple[UUID, UUID, tuple[UUID, ...], UUID],
) -> None:
    home_id, confirmation_id, member_ids, user_id = approval_fixture
    recorder = ResumeRecorder()
    response = _client(user_id, recorder).post(
        f"/confirm/{confirmation_id}", json={"action": "accept"}
    )
    assert response.status_code == 202, response.text
    assert response.json() == {"status": "applied"}
    assert recorder.requests == []
    with connect(DatabaseSettings.load().database_url) as connection:
        assert connection.execute(
            "SELECT status FROM app.pending_confirmations WHERE id = %s", (confirmation_id,)
        ).fetchone() == ("applied",)
        assert connection.execute(
            "SELECT count(*) FROM app.change_log WHERE confirmation_id = %s",
            (confirmation_id,),
        ).fetchone() == (1,)
        job = connection.execute(
            "SELECT kind, payload->>'member_id' FROM app.worker_jobs WHERE idempotency_key = %s",
            (f"change-applied:{confirmation_id}",),
        ).fetchone()
        assert job == ("change_applied", str(member_ids[0]))
        assert connection.execute(
            "SELECT media_photos_enabled, media_clips_enabled FROM app.homes WHERE id = %s",
            (home_id,),
        ).fetchone() == (True, False)


def test_non_approver_and_extra_identity_fields_are_rejected(
    approval_fixture: tuple[UUID, UUID, tuple[UUID, ...], UUID],
) -> None:
    _, confirmation_id, _, user_id = approval_fixture
    response = _client(user_id).post(
        f"/confirm/{confirmation_id}",
        json={"action": "accept", "user_id": str(user_id)},
    )
    assert response.status_code == 422
    forbidden = _client(uuid4()).post(
        f"/confirm/{confirmation_id}?user_id={user_id}", json={"action": "accept"}
    )
    assert forbidden.status_code == 403


def test_duplicate_caller_approval_resumes_once_and_does_not_apply_inline(
    caller_confirmation_fixture: tuple[UUID, UUID],
) -> None:
    """Repeated accepts are idempotent; the agent owns resumed batch application."""
    confirmation_id, user_id = caller_confirmation_fixture
    recorder = ResumeRecorder()
    client = _client(user_id, recorder)
    first = client.post(f"/confirm/{confirmation_id}", json={"action": "accept"})
    second = client.post(f"/confirm/{confirmation_id}", json={"action": "accept"})

    assert first.status_code == second.status_code == 202
    assert first.json() == second.json() == {"status": "approved"}
    assert len(recorder.requests) == 1
    assert recorder.requests[0][:2] == (confirmation_id, "accept")
    assert recorder.requests[0][2] is False
    assert isinstance(recorder.requests[0][3], str)
    assert require_ulid(recorder.requests[0][3]) == recorder.requests[0][3]
    with connect(DatabaseSettings.load().database_url) as connection:
        assert connection.execute(
            "SELECT away_note FROM app.homes WHERE holder_user_id = %s", (user_id,)
        ).fetchone() == (None,)


def test_declined_caller_confirmation_never_changes_target_state(
    caller_confirmation_fixture: tuple[UUID, UUID],
) -> None:
    """A decline resumes once and leaves the target unchanged."""
    confirmation_id, user_id = caller_confirmation_fixture
    recorder = ResumeRecorder()
    response = _client(user_id, recorder).post(
        f"/confirm/{confirmation_id}", json={"action": "decline"}
    )

    assert response.status_code == 202
    assert response.json() == {"status": "declined"}
    assert len(recorder.requests) == 1
    assert recorder.requests[0][:2] == (confirmation_id, "decline")
    assert recorder.requests[0][2] is False
    assert isinstance(recorder.requests[0][3], str)
    assert require_ulid(recorder.requests[0][3]) == recorder.requests[0][3]
    with connect(DatabaseSettings.load().database_url) as connection:
        assert connection.execute(
            "SELECT away_note FROM app.homes WHERE holder_user_id = %s", (user_id,)
        ).fetchone() == (None,)


def test_final_multi_party_approval_rejects_changed_initiator_membership(
    approval_fixture: tuple[UUID, UUID, tuple[UUID, ...], UUID],
) -> None:
    """A valid second approver cannot apply a batch after initiator permissions change."""
    home_id, confirmation_id, member_ids, responder_user_id = approval_fixture
    with connect(DatabaseSettings.load().database_url) as connection:
        connection.execute(
            "UPDATE app.members SET can_look_in = TRUE WHERE id = %s",
            (member_ids[0],),
        )

    response = _client(responder_user_id).post(
        f"/confirm/{confirmation_id}", json={"action": "accept"}
    )
    assert response.status_code == 403
    with connect(DatabaseSettings.load().database_url) as connection:
        assert connection.execute(
            "SELECT status, approved_by_ids FROM app.pending_confirmations WHERE id = %s",
            (confirmation_id,),
        ).fetchone() == ("pending", [member_ids[0]])
        assert connection.execute(
            "SELECT media_sharing_enabled FROM app.homes WHERE id = %s", (home_id,)
        ).fetchone() == (False,)
