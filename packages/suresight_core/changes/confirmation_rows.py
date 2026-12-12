"""Decode persisted confirmation rows into typed domain records."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import cast
from uuid import UUID

from suresight_core.authz.session_tokens import MemberAccessRole
from suresight_core.changes.confirmation_types import (
    ApprovalChannel,
    ApprovalMode,
    ConfirmationStatus,
    PendingConfirmation,
)


def confirmation_from_row(row: Sequence[object]) -> PendingConfirmation:
    if len(row) != 17:
        raise RuntimeError("Postgres returned an invalid confirmation row")
    changes = row[13]
    if not isinstance(changes, list):
        raise RuntimeError("Postgres returned invalid confirmation changes")
    return PendingConfirmation(
        id=_required_uuid(row[0], "id"),
        home_id=_required_uuid(row[1], "home_id"),
        actor_member_id=_required_uuid(row[2], "actor_member_id"),
        actor_user_id=_required_uuid(row[3], "actor_user_id"),
        actor_role=cast(
            MemberAccessRole,
            _literal(row[4], ("holder", "manager", "circle_member"), "actor_role"),
        ),
        actor_can_look_in=_required_bool(row[5], "actor_can_look_in"),
        actor_is_person_at_home=_required_bool(row[6], "actor_is_person_at_home"),
        elicitation_id=_required_str(row[7], "elicitation_id"),
        langgraph_thread_id=_optional_str(row[8], "langgraph_thread_id"),
        approval_mode=cast(
            ApprovalMode, _literal(row[9], ("caller_only", "multi_party"), "approval_mode")
        ),
        channel=cast(ApprovalChannel, _literal(row[10], ("app", "sms", "alexa"), "channel")),
        required_approver_ids=_uuid_array(row[11], "required_approver_ids"),
        approved_by_ids=_uuid_array(row[12], "approved_by_ids"),
        changes=tuple(_json_object(change) for change in cast(list[object], changes)),
        batch_hash=_required_str(row[14], "batch_hash"),
        status=cast(
            ConfirmationStatus,
            _literal(
                row[15],
                ("pending", "approved", "declined", "expired", "superseded", "applied"),
                "status",
            ),
        ),
        expires_at=_required_datetime(row[16], "expires_at"),
    )


def _required_uuid(value: object, field: str) -> UUID:
    if not isinstance(value, UUID):
        raise RuntimeError(f"Postgres returned a non-UUID {field}")
    return value


def _uuid_array(value: object, field: str) -> tuple[UUID, ...]:
    if not isinstance(value, list):
        raise RuntimeError(f"Postgres returned an invalid {field} UUID array")
    items = cast(list[object], value)
    if any(not isinstance(item, UUID) for item in items):
        raise RuntimeError(f"Postgres returned an invalid {field} UUID array")
    return tuple(cast(list[UUID], items))


def _required_str(value: object, field: str) -> str:
    if not isinstance(value, str):
        raise RuntimeError(f"Postgres returned a non-string {field}")
    return value


def _optional_str(value: object, field: str) -> str | None:
    if value is not None and not isinstance(value, str):
        raise RuntimeError(f"Postgres returned an invalid {field}")
    return value


def _required_datetime(value: object, field: str) -> datetime:
    if not isinstance(value, datetime):
        raise RuntimeError(f"Postgres returned an invalid {field}")
    return value


def _required_bool(value: object, field: str) -> bool:
    if type(value) is not bool:
        raise RuntimeError(f"Postgres returned an invalid {field}")
    return value


def _literal(value: object, choices: tuple[str, ...], field: str) -> str:
    if not isinstance(value, str) or value not in choices:
        raise RuntimeError(f"Postgres returned an invalid {field}")
    return value


def _json_object(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise RuntimeError("Postgres returned a non-object change")
    result = cast(dict[object, object], value)
    if any(not isinstance(key, str) for key in result):
        raise RuntimeError("Postgres returned a non-object change")
    return cast(dict[str, object], result)
