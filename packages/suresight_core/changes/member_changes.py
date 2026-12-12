"""Member changes for atomic confirmed change application."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import cast
from uuid import UUID

from psycopg import Connection

from suresight_core.changes.application_errors import ChangeApplicationError
from suresight_core.changes.change_values import (
    mapping_value,
    string_list_param,
    string_param,
    string_value,
    uuid_from_text,
)
from suresight_core.changes.target_rows import resolve_member, select_target_row, update_target_row


def update_member(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    params: Mapping[str, object],
    now: datetime,
) -> list[dict[str, object]]:
    fields: dict[str, object] = {}
    if "gets" in params:
        fields["gets"] = cast(list[str], params["gets"])
    if "escalation_rank" in params:
        fields["escalation_rank"] = params["escalation_rank"]
    return update_member_fields(
        connection,
        home_id,
        resolve_member(connection, home_id, string_param(params, "member_id")),
        "members",
        fields,
        now=now,
    )


def remove_member(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    actor_member_id: UUID,
    actor_role: str,
    actor_is_person_at_home: bool,
    target_member_id: UUID,
    now: datetime,
) -> list[dict[str, object]]:
    """Remove an eligible member or let a resident clear only their own flag."""
    row = connection.execute(
        """
        SELECT id, role, invite_status, is_person_at_home
        FROM app.members
        WHERE id = %s AND home_id = %s
        FOR UPDATE
        """,
        (target_member_id, home_id),
    ).fetchone()
    if row is None:
        raise ChangeApplicationError("NOT_FOUND", "The member is not in this home")
    if target_member_id == actor_member_id:
        if not actor_is_person_at_home or row[3] is not True:
            raise ChangeApplicationError(
                "FORBIDDEN_ROLE", "Only a person at home can clear their own resident status"
            )
        before = select_target_row(connection, "members", home_id, target_member_id)
        if before is None:
            raise ChangeApplicationError("NOT_FOUND", "The member is not in this home")
        return update_target_row(
            connection,
            "members",
            home_id,
            target_member_id,
            {"is_person_at_home": False},
            before=before,
            now=now,
        )
    if actor_role not in {"holder", "manager"}:
        raise ChangeApplicationError(
            "FORBIDDEN_ROLE", "Only the holder or a manager can remove another member"
        )
    if row[1] == "holder":
        raise ChangeApplicationError("FORBIDDEN_ROLE", "The account holder cannot be removed")
    if row[2] == "accepted" and row[3] is True:
        resident_rows = connection.execute(
            """SELECT id FROM app.members
               WHERE home_id = %s AND invite_status = 'accepted'
                 AND is_person_at_home IS TRUE
               FOR UPDATE""",
            (home_id,),
        ).fetchall()
        if len(resident_rows) == 1:
            raise ChangeApplicationError(
                "CONFLICT", "The sole accepted person-at-home member cannot be removed"
            )
    before = select_target_row(connection, "members", home_id, target_member_id)
    if before is None:
        raise ChangeApplicationError("NOT_FOUND", "The member is not in this home")
    return update_target_row(
        connection,
        "members",
        home_id,
        target_member_id,
        {"invite_status": "revoked"},
        before=before,
        now=now,
    )


def set_manager(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    member_id: UUID,
    is_manager: bool,
    now: datetime,
) -> list[dict[str, object]]:
    row = select_target_row(connection, "members", home_id, member_id)
    if row is None:
        raise ChangeApplicationError("NOT_FOUND", "The member is not in this home")
    current_role = row.get("role")
    if current_role not in {"manager", "circle_member"}:
        raise ChangeApplicationError("VALIDATION", "Only a circle member can be made a manager")
    return update_target_row(
        connection,
        "members",
        home_id,
        member_id,
        {"role": "manager" if is_manager else "circle_member"},
        before=row,
        now=now,
    )


def set_person_at_home(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    actor_member_id: UUID,
    actor_role: str,
    target_member_id: UUID,
    is_person_at_home: bool,
    now: datetime,
) -> list[dict[str, object]]:
    """Assign or clear resident status for a different accepted member."""
    if actor_role not in {"holder", "manager"}:
        raise ChangeApplicationError(
            "FORBIDDEN_ROLE", "Only a holder or manager can assign resident status"
        )
    if target_member_id == actor_member_id:
        raise ChangeApplicationError(
            "FORBIDDEN_ROLE", "A member cannot assign resident status to themself"
        )
    before = select_target_row(connection, "members", home_id, target_member_id)
    if before is None or before.get("invite_status") != "accepted":
        raise ChangeApplicationError("NOT_FOUND", "The accepted member is not in this home")
    if before.get("role") not in {"holder", "manager", "circle_member"}:
        raise ChangeApplicationError("VALIDATION", "The target member has an invalid access level")
    return update_target_row(
        connection,
        "members",
        home_id,
        target_member_id,
        {"is_person_at_home": is_person_at_home},
        before=before,
        now=now,
    )


def set_escalation_order(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    params: Mapping[str, object],
    now: datetime,
) -> list[dict[str, object]]:
    member_ids = [uuid_from_text(item) for item in string_list_param(params, "member_ids")]
    rows = connection.execute(
        """
        SELECT to_jsonb(member) FROM app.members AS member
        WHERE member.home_id = %s AND member.id = ANY(%s)
        ORDER BY member.id FOR UPDATE
        """,
        (home_id, member_ids),
    ).fetchall()
    before_by_id = {
        string_value(mapping_value(row[0])["id"]): mapping_value(row[0]) for row in rows
    }
    if set(before_by_id) != {str(member_id) for member_id in member_ids}:
        raise ChangeApplicationError(
            "NOT_FOUND", "Every escalation member must belong to this home"
        )
    snapshots: list[dict[str, object]] = []
    for rank, member_id in enumerate(member_ids, start=1):
        snapshots.extend(
            update_target_row(
                connection,
                "members",
                home_id,
                member_id,
                {"escalation_rank": rank},
                before=before_by_id[str(member_id)],
                now=now,
            )
        )
    return snapshots


def update_member_fields(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    member_id: UUID,
    table: str,
    updates: Mapping[str, object],
    *,
    now: datetime,
    excluded_roles: set[str] | None = None,
) -> list[dict[str, object]]:
    before = select_target_row(connection, table, home_id, member_id)
    if before is None:
        raise ChangeApplicationError("NOT_FOUND", "The member is not in this home")
    role = before.get("role")
    if excluded_roles and isinstance(role, str) and role in excluded_roles:
        raise ChangeApplicationError(
            "FORBIDDEN_ROLE", "This member cannot be changed by this action"
        )
    return update_target_row(connection, table, home_id, member_id, updates, before=before, now=now)
