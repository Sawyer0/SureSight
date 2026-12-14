"""Real-Postgres tests for atomic V1 change application and undo."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, time, timedelta
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from psycopg import Connection, connect
from psycopg.types.json import Jsonb
from services.mcp.change_application import apply_approved_change_batch

from database_settings import DatabaseSettings
from support_keys import SureSightTestKeys
from suresight_core.authz.session_tokens import (
    MemberAccessRole,
    SessionClaims,
    SessionIdentityError,
)
from suresight_core.changes.application import (
    ChangeApplicationError,
    apply_confirmed_changes,
    clear_invitation_delivery_secret,
)
from suresight_core.changes.confirmation_types import ConfirmationError, PendingConfirmation
from suresight_core.changes.confirmations import (
    create_pending_confirmation,
    record_confirmation_response,
    supersede_pending_confirmation,
)
from suresight_core.changes.contracts import ValidatedChange, canonical_batch_hash
from suresight_core.jobs.ids import new_ulid
from suresight_core.ring.crypto import TokenKeyring, decrypt_invitation_token


@pytest.fixture
def home_and_holder() -> Iterator[tuple[UUID, UUID, UUID]]:
    """Create a home and accepted holder in the real Postgres test database."""
    user_id, home_id, member_id = uuid4(), uuid4(), uuid4()
    with connect(DatabaseSettings.load().database_url) as connection:
        connection.execute(
            "INSERT INTO app.users (id, display_name) VALUES (%s, %s)", (user_id, "Holder")
        )
        connection.execute(
            "INSERT INTO app.homes (id, holder_user_id, name) VALUES (%s, %s, %s)",
            (home_id, user_id, "Change application"),
        )
        connection.execute(
            """
            INSERT INTO app.members (
                id, home_id, user_id, short_ref, display_name, role, invite_status
            ) VALUES (%s, %s, %s, 'holder-fixture', 'Holder', 'holder', 'accepted')
            """,
            (member_id, home_id, user_id),
        )
    yield home_id, user_id, member_id
    with connect(DatabaseSettings.load().database_url) as connection:
        connection.execute("DELETE FROM app.homes WHERE id = %s", (home_id,))
        connection.execute("DELETE FROM app.users WHERE id = %s", (user_id,))


def _approved_confirmation(
    connection: Connection[tuple[object, ...]],
    *,
    home_id: UUID,
    user_id: UUID,
    member_id: UUID,
    changes: tuple[ValidatedChange, ...],
    now: datetime,
    actor_role: MemberAccessRole = "holder",
    actor_is_person_at_home: bool = False,
) -> PendingConfirmation:
    confirmation_id = uuid4()
    digest = canonical_batch_hash(changes)
    expires_at = now + timedelta(minutes=15)
    access_change_types = {
        "invite_person_at_home",
        "invite_member",
        "set_manager",
        "set_person_at_home",
        "set_look_in_access",
        "set_camera_virtual_sensors",
    }
    needs_access_approver = any(change.kind in access_change_types for change in changes)
    needs_resident_approver = any(change.kind == "set_media_sharing" for change in changes)
    approver_ids = (member_id,)
    approved_by_ids = approver_ids
    approval_mode = "caller_only"
    if needs_access_approver or needs_resident_approver:
        row = connection.execute(
            """SELECT id FROM app.members
                 WHERE home_id = %s AND user_id IS DISTINCT FROM %s
                   AND invite_status = 'accepted'
                   AND (NOT %s OR role IN ('holder', 'manager'))
                   AND (NOT %s OR is_person_at_home IS TRUE)
                 ORDER BY id LIMIT 1""",
            (home_id, user_id, needs_access_approver, needs_resident_approver),
        ).fetchone()
        if row is None:
            approver_user_id, approver_id = uuid4(), uuid4()
            connection.execute(
                "INSERT INTO app.users (id, display_name) VALUES (%s, 'Independent approver')",
                (approver_user_id,),
            )
            approver_role = "manager" if needs_access_approver else "circle_member"
            connection.execute(
                """INSERT INTO app.members (
                       id, home_id, user_id, short_ref, display_name, role,
                       is_person_at_home, invite_status
                   ) VALUES (%s, %s, %s, %s, 'Independent approver', %s, %s, 'accepted')""",
                (
                    approver_id,
                    home_id,
                    approver_user_id,
                    f"approver-{approver_id}",
                    approver_role,
                    needs_resident_approver,
                ),
            )
        else:
            if not isinstance(row[0], UUID):
                raise RuntimeError("Postgres returned an invalid approver membership ID")
            approver_id = row[0]
        approver_ids = (approver_id,)
        approved_by_ids = approver_ids
        approval_mode = "multi_party"
    connection.execute(
        """
        INSERT INTO app.pending_confirmations (
            id, home_id, actor_member_id, actor_user_id, actor_role,
            actor_can_look_in, actor_is_person_at_home, elicitation_id, approval_mode, channel,
            required_approver_ids, approved_by_ids, changes, batch_hash,
            status, expires_at
        ) VALUES (
            %s, %s, %s, %s, %s, FALSE, %s, %s, %s, 'app',
            %s, %s, %s, %s, 'approved', %s
        )
        """,
        (
            confirmation_id,
            home_id,
            member_id,
            user_id,
            actor_role,
            actor_is_person_at_home,
            f"elicit-{confirmation_id}",
            approval_mode,
            list(approver_ids),
            list(approved_by_ids),
            Jsonb([change.as_json() for change in changes]),
            digest,
            expires_at,
        ),
    )
    return PendingConfirmation(
        id=confirmation_id,
        home_id=home_id,
        actor_member_id=member_id,
        actor_user_id=user_id,
        actor_role=actor_role,
        actor_can_look_in=False,
        actor_is_person_at_home=actor_is_person_at_home,
        elicitation_id=f"elicit-{confirmation_id}",
        langgraph_thread_id=None,
        approval_mode=approval_mode,
        channel="app",
        required_approver_ids=approver_ids,
        approved_by_ids=approved_by_ids,
        changes=tuple(change.as_json() for change in changes),
        batch_hash=digest,
        status="approved",
        expires_at=expires_at,
    )


def test_resident_can_clear_own_flag_without_revoking_membership(
    home_and_holder: tuple[UUID, UUID, UUID],
) -> None:
    """An active resident can leave while keeping their access level."""
    home_id = home_and_holder[0]
    resident_user_id, resident_member_id = uuid4(), uuid4()
    now = datetime.now(UTC)
    with connect(DatabaseSettings.load().database_url) as connection:
        connection.execute("INSERT INTO app.users (id) VALUES (%s)", (resident_user_id,))
        connection.execute(
            """INSERT INTO app.members (
                   id, home_id, user_id, short_ref, display_name, role,
                   is_person_at_home, invite_status
               ) VALUES (%s, %s, %s, 'resident-self', 'Resident',
                         'manager', TRUE, 'accepted')""",
            (resident_member_id, home_id, resident_user_id),
        )
        change = ValidatedChange("remove_member", {"member_id": "resident-self"})
        confirmation = _approved_confirmation(
            connection,
            home_id=home_id,
            user_id=resident_user_id,
            member_id=resident_member_id,
            changes=(change,),
            now=now,
            actor_role="manager",
            actor_is_person_at_home=True,
        )

        apply_confirmed_changes(connection, confirmation, now)

        assert connection.execute(
            "SELECT role, is_person_at_home, invite_status FROM app.members WHERE id = %s",
            (resident_member_id,),
        ).fetchone() == ("manager", False, "accepted")
        assert connection.execute(
            "SELECT actor_role, actor_is_person_at_home FROM app.change_log "
            "WHERE confirmation_id = %s",
            (confirmation.id,),
        ).fetchone() == ("manager", True)


def test_manager_cannot_remove_holder_or_sole_resident(
    home_and_holder: tuple[UUID, UUID, UUID],
) -> None:
    """Member removal protects the account holder and last flagged resident."""
    home_id, _, holder_member_id = home_and_holder
    manager_user_id, manager_member_id = uuid4(), uuid4()
    resident_user_id, resident_member_id = uuid4(), uuid4()
    now = datetime.now(UTC)
    with connect(DatabaseSettings.load().database_url) as connection:
        connection.execute(
            "INSERT INTO app.users (id) VALUES (%s), (%s)",
            (manager_user_id, resident_user_id),
        )
        connection.execute(
            """INSERT INTO app.members (
                   id, home_id, user_id, short_ref, display_name, role,
                   invite_status, is_person_at_home
               ) VALUES (%s, %s, %s, 'manager-actor', 'Manager', 'manager', 'accepted', FALSE),
                        (%s, %s, %s, 'sole-resident', 'Resident',
                         'circle_member', 'accepted', TRUE)""",
            (
                manager_member_id,
                home_id,
                manager_user_id,
                resident_member_id,
                home_id,
                resident_user_id,
            ),
        )
        for target, expected_error in (
            ("holder-fixture", "account holder cannot be removed"),
            ("sole-resident", "sole accepted person-at-home member"),
        ):
            change = ValidatedChange("remove_member", {"member_id": target})
            confirmation = _approved_confirmation(
                connection,
                home_id=home_id,
                user_id=manager_user_id,
                member_id=manager_member_id,
                changes=(change,),
                now=now,
                actor_role="manager",
            )
            with (
                pytest.raises(ChangeApplicationError, match=expected_error),
                connection.transaction(),
            ):
                apply_confirmed_changes(connection, confirmation, now)

        assert connection.execute(
            "SELECT invite_status FROM app.members WHERE id = %s", (holder_member_id,)
        ).fetchone() == ("accepted",)
        assert connection.execute(
            "SELECT invite_status FROM app.members WHERE id = %s", (resident_member_id,)
        ).fetchone() == ("accepted",)


def test_apply_is_atomic_idempotent_and_undo_restores_before_values(
    home_and_holder: tuple[UUID, UUID, UUID],
) -> None:
    """A retry reuses its audit ref and undo restores the original home values."""
    home_id, user_id, member_id = home_and_holder
    now = datetime.now(UTC)
    changes = (
        ValidatedChange(
            "set_away",
            {"until": (now + timedelta(hours=2)).isoformat(), "note": "Travel"},
        ),
    )
    with connect(DatabaseSettings.load().database_url) as connection:
        connection.execute("BEGIN")
        try:
            confirmation = _approved_confirmation(
                connection,
                home_id=home_id,
                user_id=user_id,
                member_id=member_id,
                changes=changes,
                now=now,
            )
            applied = apply_confirmed_changes(connection, confirmation, now)
            assert len(applied) == 1 and applied[0].change_type == "set_away"
            retried = apply_confirmed_changes(connection, confirmation, now)
            assert retried == applied
            away_row = connection.execute(
                "SELECT away_until IS NOT NULL, away_note FROM app.homes WHERE id = %s",
                (home_id,),
            ).fetchone()
            assert away_row == (True, "Travel")

            undo_changes = (ValidatedChange("undo", {"change_id": applied[0].short_ref}),)
            undo_confirmation = _approved_confirmation(
                connection,
                home_id=home_id,
                user_id=user_id,
                member_id=member_id,
                changes=undo_changes,
                now=now,
            )
            reversal = apply_confirmed_changes(connection, undo_confirmation, now)
            assert len(reversal) == 1 and reversal[0].change_type == "undo"
            assert apply_confirmed_changes(connection, undo_confirmation, now) == reversal
            restored = connection.execute(
                "SELECT away_until, away_note FROM app.homes WHERE id = %s", (home_id,)
            ).fetchone()
            assert restored == (None, None)
            assert connection.execute(
                "SELECT reverses_change_id FROM app.change_log WHERE id = %s", (reversal[0].id,)
            ).fetchone() == (applied[0].id,)
        finally:
            connection.rollback()


def test_failed_batch_rolls_back_target_and_audit_rows(
    home_and_holder: tuple[UUID, UUID, UUID],
) -> None:
    """A failed later target update leaves earlier target and audit writes absent."""
    home_id, user_id, member_id = home_and_holder
    now = datetime.now(UTC)
    changes = (
        ValidatedChange("set_away", {"until": None, "note": ""}),
        ValidatedChange("remove_member", {"member_id": "m-999999"}),
    )
    with connect(DatabaseSettings.load().database_url) as connection:
        connection.execute("BEGIN")
        try:
            confirmation = _approved_confirmation(
                connection,
                home_id=home_id,
                user_id=user_id,
                member_id=member_id,
                changes=changes,
                now=now,
            )
            with pytest.raises(
                ChangeApplicationError, match="member reference is not in this home"
            ):
                apply_confirmed_changes(connection, confirmation, now)
            assert connection.execute(
                "SELECT away_note FROM app.homes WHERE id = %s", (home_id,)
            ).fetchone() == (None,)
            assert connection.execute(
                "SELECT count(*) FROM app.change_log WHERE confirmation_id = %s",
                (confirmation.id,),
            ).fetchone() == (0,)
        finally:
            connection.rollback()


@pytest.mark.parametrize("actor_role", ["circle_member"])
def test_non_manager_cannot_change_another_membership_or_alerts(
    home_and_holder: tuple[UUID, UUID, UUID], actor_role: MemberAccessRole
) -> None:
    """Self-scoped roles cannot target another member with member actions."""
    home_id, user_id, _holder_id = home_and_holder
    actor_id, target_id = uuid4(), uuid4()
    now = datetime.now(UTC)
    with connect(DatabaseSettings.load().database_url) as connection:
        connection.execute("BEGIN")
        try:
            for member_id, short_ref, role in (
                (actor_id, "m-2", actor_role),
                (target_id, "m-3", "circle_member"),
            ):
                connection.execute(
                    """
                    INSERT INTO app.members (
                        id, home_id, short_ref, display_name, role, invite_status
                    ) VALUES (%s, %s, %s, %s, %s, 'accepted')
                    """,
                    (member_id, home_id, short_ref, short_ref, role),
                )
            cases = (
                ValidatedChange("remove_member", {"member_id": "m-3"}),
                ValidatedChange(
                    "set_alert_preferences",
                    {"member_id": "m-3", "channels": ["push"], "quiet_hours": None},
                ),
            )
            for change in cases:
                confirmation = _approved_confirmation(
                    connection,
                    home_id=home_id,
                    user_id=user_id,
                    member_id=actor_id,
                    changes=(change,),
                    now=now,
                    actor_role=actor_role,
                )
                with pytest.raises(ChangeApplicationError, match="only"):
                    apply_confirmed_changes(connection, confirmation, now)
            assert connection.execute(
                "SELECT invite_status FROM app.members WHERE id = %s", (target_id,)
            ).fetchone() == ("accepted",)
        finally:
            connection.rollback()


def test_undo_restores_jsonb_and_removes_invitation_and_watch(
    home_and_holder: tuple[UUID, UUID, UUID],
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """Undo restores JSONB member values and removes created invitation/watch rows."""
    home_id, user_id, member_id = home_and_holder
    device_id = uuid4()
    now = datetime.now(UTC)
    keyring = TokenKeyring(
        current_version=1, keys={1: suresight_test_keys.raw("change-undo-invitation")}
    )
    with connect(DatabaseSettings.load().database_url) as connection:
        connection.execute("BEGIN")
        try:
            connection.execute("UPDATE app.members SET channels = '{}' WHERE id = %s", (member_id,))
            connection.execute(
                "UPDATE app.members SET quiet_hours = %s WHERE id = %s",
                (Jsonb({"start": "21:00", "end": "06:00"}), member_id),
            )
            connection.execute(
                """
                INSERT INTO app.devices
                    (id, home_id, ring_device_id, short_ref, name, is_camera)
                VALUES (%s, %s, 'undo-device', 'cam-1', 'Undo device', TRUE)
                """,
                (device_id, home_id),
            )
            changes = (
                ValidatedChange(
                    "set_alert_preferences",
                    {
                        "member_id": "holder-fixture",
                        "channels": ["email"],
                        "quiet_hours": {"start": "22:00", "end": "07:00"},
                    },
                ),
                ValidatedChange(
                    "invite_member",
                    {"name": "Undo invite", "email": "undo@example.test"},
                ),
                ValidatedChange(
                    "set_watch",
                    {
                        "device": "cam-1",
                        "question": "Is the entry clear?",
                        "at": ["22:00"],
                        "notify": [str(member_id)],
                        "until": (now + timedelta(days=1)).isoformat(),
                    },
                ),
            )
            for change in changes:
                confirmation = _approved_confirmation(
                    connection,
                    home_id=home_id,
                    user_id=user_id,
                    member_id=member_id,
                    changes=(change,),
                    now=now,
                )
                applied = apply_confirmed_changes(
                    connection,
                    confirmation,
                    now,
                    invitation_keyring=keyring,
                )
                undo_confirmation = _approved_confirmation(
                    connection,
                    home_id=home_id,
                    user_id=user_id,
                    member_id=member_id,
                    changes=(ValidatedChange("undo", {"change_id": applied[0].short_ref}),),
                    now=now,
                )
                apply_confirmed_changes(connection, undo_confirmation, now)
            assert connection.execute(
                "SELECT channels, quiet_hours FROM app.members WHERE id = %s", (member_id,)
            ).fetchone() == ([], {"start": "21:00", "end": "06:00"})
            assert connection.execute(
                "SELECT count(*) FROM app.member_invitations WHERE home_id = %s", (home_id,)
            ).fetchone() == (0,)
            assert connection.execute(
                "SELECT count(*) FROM app.watches WHERE home_id = %s", (home_id,)
            ).fetchone() == (0,)
        finally:
            connection.rollback()


def test_pending_confirmation_cannot_mutate_target_state(
    home_and_holder: tuple[UUID, UUID, UUID],
) -> None:
    """A stale caller object cannot bypass the persisted approval state."""
    home_id, user_id, member_id = home_and_holder
    now = datetime.now(UTC)
    changes = (ValidatedChange("set_away", {"until": None, "note": "Not yet"}),)
    with connect(DatabaseSettings.load().database_url) as connection:
        connection.execute("BEGIN")
        try:
            confirmation = _approved_confirmation(
                connection,
                home_id=home_id,
                user_id=user_id,
                member_id=member_id,
                changes=changes,
                now=now,
            )
            connection.execute(
                "UPDATE app.pending_confirmations SET status = 'pending' WHERE id = %s",
                (confirmation.id,),
            )
            with pytest.raises(ChangeApplicationError, match="not approved"):
                apply_confirmed_changes(
                    connection,
                    replace(confirmation, status="pending"),
                    now,
                )
            assert connection.execute(
                "SELECT away_note FROM app.homes WHERE id = %s", (home_id,)
            ).fetchone() == (None,)
            assert connection.execute(
                "SELECT count(*) FROM app.change_log WHERE confirmation_id = %s",
                (confirmation.id,),
            ).fetchone() == (0,)
        finally:
            connection.rollback()


def test_mcp_boundary_revalidates_identity_and_approved_batch(
    home_and_holder: tuple[UUID, UUID, UUID],
) -> None:
    """MCP applies only the exact approved batch for the still-current actor."""
    home_id, user_id, member_id = home_and_holder
    now = datetime.now(UTC)
    change = ValidatedChange("set_away", {"until": None, "note": "Home"})
    claims = SessionClaims(
        iss="suresight-host",
        aud="suresight-mcp",
        jti=new_ulid(),
        iat=int(now.timestamp()),
        exp=int(now.timestamp()) + 120,
        user_id=user_id,
        member_id=member_id,
        home_id=home_id,
        role="holder",
        is_person_at_home=False,
        can_look_in=False,
        channel="app",
    )
    with connect(DatabaseSettings.load().database_url) as connection:
        connection.execute("BEGIN")
        try:
            confirmation = _approved_confirmation(
                connection,
                home_id=home_id,
                user_id=user_id,
                member_id=member_id,
                changes=(change,),
                now=now,
            )
            wrong_batch = [{"type": "set_look_in_pause", "params": {"paused": True}}]
            with pytest.raises(SessionIdentityError, match="does not match its approval"):
                apply_approved_change_batch(
                    connection,
                    claims,
                    confirmation.id,
                    wrong_batch,
                    now,
                )
            assert connection.execute(
                "SELECT away_note FROM app.homes WHERE id = %s", (home_id,)
            ).fetchone() == (None,)

            submitted = [change.as_json()]
            applied = apply_approved_change_batch(
                connection,
                claims,
                confirmation.id,
                submitted,
                now,
            )
            assert len(applied) == 1
            assert (
                apply_approved_change_batch(
                    connection,
                    claims,
                    confirmation.id,
                    submitted,
                    now,
                )
                == applied
            )
            assert connection.execute(
                "SELECT status FROM app.pending_confirmations WHERE id = %s",
                (confirmation.id,),
            ).fetchone() == ("applied",)
        finally:
            connection.rollback()


def test_invitation_application_persists_only_encrypted_delivery_secret(
    home_and_holder: tuple[UUID, UUID, UUID],
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """The invitation job carries its id while only the token hash/envelope persist."""
    home_id, user_id, member_id = home_and_holder
    now = datetime.now(UTC)
    keyring = TokenKeyring(
        current_version=3, keys={3: suresight_test_keys.raw("change-application-invitation")}
    )
    changes = (
        ValidatedChange(
            "invite_member",
            {
                "name": "Circle member",
                "email": "circle@example.test",
                "gets": ["emergencies"],
                "can_look_in": False,
            },
        ),
        ValidatedChange(
            "invite_person_at_home",
            {"name": "Resident", "phone": "+15555550123"},
        ),
    )
    with connect(DatabaseSettings.load().database_url) as connection:
        connection.execute("BEGIN")
        try:
            confirmation = _approved_confirmation(
                connection,
                home_id=home_id,
                user_id=user_id,
                member_id=member_id,
                changes=changes,
                now=now,
            )
            apply_confirmed_changes(
                connection,
                confirmation,
                now,
                invitation_keyring=keyring,
            )
            invitations = connection.execute(
                """
                SELECT id, token_hash, token_key_version, token_enc, expires_at, contact
                FROM app.member_invitations WHERE home_id = %s
                """,
                (home_id,),
            ).fetchall()
            assert len(invitations) == 2
            invitation_ids: set[UUID] = set()
            for invitation in invitations:
                invitation_id, token_hash, key_version, token_envelope, expires_at, contact = (
                    invitation
                )
                invitation_ids.add(invitation_id)
                assert contact in {"circle@example.test", "+15555550123"}
                assert key_version == keyring.current_version
                assert isinstance(token_envelope, bytes)
                token = decrypt_invitation_token(
                    keyring,
                    invitation_id,
                    key_version,
                    token_envelope,
                )
                assert hashlib.sha256(token.encode("ascii")).hexdigest() == token_hash
                assert expires_at == now + timedelta(days=7)
            jobs = connection.execute(
                """
                SELECT payload FROM app.worker_jobs
                WHERE kind = 'member_invitation' AND home_id = %s
                """,
                (home_id,),
            ).fetchall()
            assert {job[0]["invitation_id"] for job in jobs} == {
                str(invitation_id) for invitation_id in invitation_ids
            }
            for invitation_id in invitation_ids:
                assert clear_invitation_delivery_secret(connection, invitation_id, now) is True
                assert clear_invitation_delivery_secret(connection, invitation_id, now) is False
                assert connection.execute(
                    "SELECT token_enc FROM app.member_invitations WHERE id = %s",
                    (invitation_id,),
                ).fetchone() == (None,)
        finally:
            connection.rollback()


def test_member_and_home_change_types_update_their_owned_rows(
    home_and_holder: tuple[UUID, UUID, UUID],
) -> None:
    """Every reversible member, home, device, and watch type reaches its target."""
    home_id, user_id, holder_id = home_and_holder
    manager_id, manager_user_id, resident_id, device_id = uuid4(), uuid4(), uuid4(), uuid4()
    now = datetime.now(UTC)
    with connect(DatabaseSettings.load().database_url) as connection:
        connection.execute("BEGIN")
        try:
            connection.execute(
                "INSERT INTO app.users (id, display_name) VALUES (%s, 'Manager')",
                (manager_user_id,),
            )
            connection.execute(
                """
                INSERT INTO app.members (
                    id, home_id, user_id, short_ref, display_name, role, invite_status, gets
                ) VALUES (%s, %s, %s, 'm-2', 'Manager', 'circle_member', 'accepted', %s),
                         (%s, %s, NULL, 'm-3', 'Resident', 'circle_member', 'accepted', %s)
                """,
                (
                    manager_id,
                    home_id,
                    manager_user_id,
                    ["emergencies"],
                    resident_id,
                    home_id,
                    ["check_ins"],
                ),
            )
            connection.execute(
                """
                INSERT INTO app.devices
                    (id, home_id, ring_device_id, short_ref, name, is_camera)
                VALUES (%s, %s, 'ring-device', 'cam-1', 'Front door', TRUE)
                """,
                (device_id, home_id),
            )

            changes_by_batch = (
                (
                    ValidatedChange(
                        "update_member",
                        {
                            "member_id": "m-2",
                            "gets": ["emergencies", "check_ins"],
                            "escalation_rank": 4,
                        },
                    ),
                    ValidatedChange("set_manager", {"member_id": "m-2", "is_manager": True}),
                    ValidatedChange(
                        "set_escalation_order",
                        {"member_ids": [str(holder_id), str(manager_id)]},
                    ),
                    ValidatedChange("set_look_in_access", {"member_id": "m-2", "allowed": True}),
                ),
                (
                    ValidatedChange(
                        "set_alert_preferences",
                        {
                            "member_id": "m-2",
                            "channels": ["push", "email"],
                            "quiet_hours": {"start": "22:00", "end": "07:00"},
                        },
                    ),
                ),
                (
                    ValidatedChange(
                        "set_daily_check_in",
                        {
                            "enabled": True,
                            "days": [1, 3],
                            "time": "08:30",
                            "channel": "tap_text",
                            "wait_minutes": 45,
                        },
                    ),
                    ValidatedChange("set_look_in_pause", {"paused": True}),
                    ValidatedChange("set_media_sharing", {"photos": True, "clips": False}),
                    ValidatedChange(
                        "set_away",
                        {"until": (now + timedelta(days=1)).isoformat(), "note": "Travel"},
                    ),
                    ValidatedChange("set_camera_checks", {"device_id": "cam-1", "enabled": False}),
                ),
                (
                    ValidatedChange(
                        "set_watch",
                        {
                            "device": "cam-1",
                            "question": "Is the front door clear?",
                            "at": ["22:00"],
                            "notify": [str(manager_id)],
                            "until": (now + timedelta(days=1)).isoformat(),
                        },
                    ),
                    ValidatedChange(
                        "set_nightly_sweep",
                        {"enabled": True, "time": "23:00", "notify": [str(manager_id)]},
                    ),
                    ValidatedChange(
                        "set_storm_check",
                        {
                            "enabled": True,
                            "zip": "02139",
                            "notify": [str(manager_id)],
                            "location_source": "zcta",
                            "location_geoid": "02139",
                        },
                    ),
                    ValidatedChange("remove_member", {"member_id": "m-3"}),
                ),
            )
            for changes in changes_by_batch:
                member_id = manager_id if changes[0].kind == "set_alert_preferences" else holder_id
                actor_role: MemberAccessRole = "manager" if member_id == manager_id else "holder"
                confirmation = _approved_confirmation(
                    connection,
                    home_id=home_id,
                    user_id=manager_user_id if member_id == manager_id else user_id,
                    member_id=member_id,
                    changes=changes,
                    now=now,
                    actor_role=actor_role,
                )
                applied = apply_confirmed_changes(connection, confirmation, now)
                assert len(applied) == len(changes)

            assert connection.execute(
                "SELECT role, can_look_in, channels, quiet_hours, escalation_rank "
                "FROM app.members WHERE id = %s",
                (manager_id,),
            ).fetchone() == (
                "manager",
                True,
                ["push", "email"],
                {"start": "22:00", "end": "07:00"},
                2,
            )
            assert connection.execute(
                "SELECT invite_status FROM app.members WHERE id = %s", (resident_id,)
            ).fetchone() == ("revoked",)
            assert connection.execute(
                "SELECT checkins_enabled, checkin_days, checkin_channel, checkin_time_local "
                "FROM app.homes WHERE id = %s",
                (home_id,),
            ).fetchone() == (True, [1, 3], "text", time(8, 30))
            assert connection.execute(
                "SELECT media_photos_enabled, media_clips_enabled, look_in_paused, away_note, "
                "nightly_sweep_enabled, storm_check_enabled, zip_code "
                "FROM app.homes WHERE id = %s",
                (home_id,),
            ).fetchone() == (True, False, True, "Travel", True, True, "02139")
            location = connection.execute(
                "SELECT weather_location_source, weather_location_geoid, weather_latitude, "
                "weather_longitude FROM app.homes WHERE id = %s",
                (home_id,),
            ).fetchone()
            assert location is not None
            assert location[0:2] == ("zcta", "02139")
            assert isinstance(location[2], float) and isinstance(location[3], float)
            assert connection.execute(
                "SELECT checks_enabled FROM app.devices WHERE id = %s", (device_id,)
            ).fetchone() == (False,)
            assert connection.execute(
                "SELECT every_minutes, at_times, notify_member_ids FROM app.watches "
                "WHERE home_id = %s",
                (home_id,),
            ).fetchone() == (None, [time(22, 0)], [manager_id])
        finally:
            connection.rollback()


def test_export_and_delete_all_data_are_not_reversible(
    home_and_holder: tuple[UUID, UUID, UUID],
) -> None:
    """Irreversible request types reject an approved undo without changing targets."""
    home_id, user_id, member_id = home_and_holder
    now = datetime.now(UTC)
    with connect(DatabaseSettings.load().database_url) as connection:
        connection.execute("BEGIN")
        try:
            for change in (
                ValidatedChange("export_data", {}),
                ValidatedChange("delete_all_data", {"confirm_phrase": "DELETE MY DATA"}),
            ):
                confirmation = _approved_confirmation(
                    connection,
                    home_id=home_id,
                    user_id=user_id,
                    member_id=member_id,
                    changes=(change,),
                    now=now,
                )
                request_id = new_ulid()
                applied = apply_confirmed_changes(
                    connection, confirmation, now, request_id=request_id
                )
                job_kind = "data_export" if change.kind == "export_data" else "ring_account_unlink"
                job_request = connection.execute(
                    "SELECT request_id FROM app.worker_jobs WHERE home_id = %s "
                    "AND idempotency_key = %s",
                    (
                        home_id,
                        f"confirmation:{confirmation.id}:{job_kind}",
                    ),
                ).fetchone()
                assert job_request == (request_id,)
                undo_confirmation = _approved_confirmation(
                    connection,
                    home_id=home_id,
                    user_id=user_id,
                    member_id=member_id,
                    changes=(ValidatedChange("undo", {"change_id": applied[0].short_ref}),),
                    now=now,
                )
                with pytest.raises(ChangeApplicationError, match="cannot be undone"):
                    apply_confirmed_changes(connection, undo_confirmation, now)
        finally:
            connection.rollback()


def test_unrelated_member_cannot_trigger_expiry_side_effects(
    home_and_holder: tuple[UUID, UUID, UUID],
) -> None:
    """Expiry cleanup only runs after a required approver passes membership ACLs."""
    home_id, user_id, member_id = home_and_holder
    now = datetime.now(UTC)
    expired_at = now - timedelta(seconds=1)
    changes = (ValidatedChange("set_away", {"until": None}),)
    with connect(DatabaseSettings.load().database_url) as connection:
        connection.execute("BEGIN")
        try:
            confirmation = _approved_confirmation(
                connection,
                home_id=home_id,
                user_id=user_id,
                member_id=member_id,
                changes=changes,
                now=now,
            )
            connection.execute(
                "UPDATE app.pending_confirmations "
                "SET status = 'pending', expires_at = %s WHERE id = %s",
                (expired_at, confirmation.id),
            )
            pending = replace(confirmation, status="pending", expires_at=expired_at)
            with pytest.raises(ConfirmationError, match="not a required approver"):
                record_confirmation_response(
                    connection,
                    confirmation_id=confirmation.id,
                    member_id=uuid4(),
                    action="accept",
                    now=now,
                )
            assert connection.execute(
                "SELECT status FROM app.pending_confirmations WHERE id = %s",
                (pending.id,),
            ).fetchone() == ("pending",)
            assert connection.execute(
                "SELECT count(*) FROM app.worker_jobs "
                "WHERE kind = 'change_expired' AND payload ->> 'confirmation_id' = %s",
                (str(confirmation.id),),
            ).fetchone() == (0,)
        finally:
            connection.rollback()


def test_confirmation_accept_and_no_answer_supersede_race_has_one_winner(
    home_and_holder: tuple[UUID, UUID, UUID],
) -> None:
    """Concurrent /confirm and no_answer transitions serialize on Postgres."""
    home_id, user_id, member_id = home_and_holder
    now = datetime.now(UTC)
    change = ValidatedChange("set_away", {"until": None})
    database_url = DatabaseSettings.load().database_url
    with connect(database_url) as connection:
        approved = _approved_confirmation(
            connection,
            home_id=home_id,
            user_id=user_id,
            member_id=member_id,
            changes=(change,),
            now=now,
        )
        connection.execute(
            """
            UPDATE app.pending_confirmations
            SET status = 'pending', approved_by_ids = ARRAY[]::uuid[],
                langgraph_thread_id = 'race-thread'
            WHERE id = %s
            """,
            (approved.id,),
        )

    barrier = Barrier(2)

    def accept() -> bool:
        with connect(database_url) as connection, connection.transaction():
            barrier.wait()
            transition = record_confirmation_response(
                connection,
                confirmation_id=approved.id,
                member_id=member_id,
                action="accept",
                now=now,
            )
            return transition.changed

    def supersede() -> bool:
        with connect(database_url) as connection, connection.transaction():
            barrier.wait()
            transition = supersede_pending_confirmation(connection, approved.id, now)
            return transition.changed

    with ThreadPoolExecutor(max_workers=2) as executor:
        accept_result = executor.submit(accept)
        supersede_result = executor.submit(supersede)
        outcomes = (accept_result.result(), supersede_result.result())

    assert sum(outcomes) == 1
    with connect(database_url) as connection:
        status = connection.execute(
            "SELECT status FROM app.pending_confirmations WHERE id = %s",
            (approved.id,),
        ).fetchone()
    assert status in {("approved",), ("superseded",)}


def test_multi_party_confirmation_enqueues_one_durable_approver_notice(
    home_and_holder: tuple[UUID, UUID, UUID],
) -> None:
    """Creating or retrying a multi-party confirmation queues one notice job."""
    home_id, user_id, member_id = home_and_holder
    person_user_id, person_member_id = uuid4(), uuid4()
    now = datetime.now(UTC)
    claims = SessionClaims(
        iss="suresight-host",
        aud="suresight-mcp",
        jti=new_ulid(),
        iat=int(now.timestamp()),
        exp=int(now.timestamp()) + 120,
        user_id=user_id,
        member_id=member_id,
        home_id=home_id,
        role="holder",
        is_person_at_home=False,
        can_look_in=False,
        channel="app",
    )
    changes = (ValidatedChange("set_media_sharing", {"photos": True, "clips": False}),)
    try:
        with connect(DatabaseSettings.load().database_url) as connection:
            connection.execute("INSERT INTO app.users (id) VALUES (%s)", (person_user_id,))
            connection.execute(
                """
                INSERT INTO app.members (
                    id, home_id, user_id, short_ref, display_name, role,
                    is_person_at_home, invite_status
                ) VALUES (%s, %s, %s, %s, 'Person at home', 'circle_member', TRUE, 'accepted')
                """,
                (person_member_id, home_id, person_user_id, f"person-{new_ulid()}"),
            )
            confirmation, created = create_pending_confirmation(
                connection,
                claims=claims,
                changes=changes,
                approval_mode="multi_party",
                channel="app",
                required_approver_ids=(person_member_id,),
                now=now,
            )
            duplicate, duplicate_created = create_pending_confirmation(
                connection,
                claims=claims,
                changes=changes,
                approval_mode="multi_party",
                channel="app",
                required_approver_ids=(person_member_id,),
                now=now,
            )

            assert created is True
            assert duplicate_created is False
            assert duplicate.id == confirmation.id
            jobs = connection.execute(
                """
                SELECT kind, payload ->> 'member_id'
                FROM app.worker_jobs
                WHERE idempotency_key LIKE %s
                """,
                (f"change-confirmation:{confirmation.id}:%",),
            ).fetchall()
            assert jobs == [("change_confirmation", str(person_member_id))]
    finally:
        with connect(DatabaseSettings.load().database_url) as connection:
            connection.execute("DELETE FROM app.users WHERE id = %s", (person_user_id,))
