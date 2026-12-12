"""Role allowlists, normalized changes, and canonical batch hashing."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import cast

from suresight_core.authz.session_tokens import SessionRole
from suresight_core.changes.change_parameters import (
    CHANGE_FIELDS,
    validate_change_parameters,
)
from suresight_core.changes.validation_errors import ChangeValidationError

_ALL_CHANGE_TYPES: tuple[str, ...] = (
    "invite_person_at_home",
    "invite_member",
    "update_member",
    "remove_member",
    "set_manager",
    "set_person_at_home",
    "set_escalation_order",
    "set_daily_check_in",
    "set_look_in_access",
    "set_look_in_pause",
    "set_media_sharing",
    "set_away",
    "set_camera_checks",
    "set_camera_virtual_sensors",
    "set_camera_event_checks",
    "set_alert_preferences",
    "undo",
    "export_data",
    "delete_all_data",
    "set_watch",
    "set_nightly_sweep",
    "set_storm_check",
)

CHANGE_TYPES_BY_ROLE: dict[SessionRole, tuple[str, ...]] = {
    "holder": _ALL_CHANGE_TYPES,
    "manager": tuple(
        kind
        for kind in _ALL_CHANGE_TYPES
        if kind
        not in {
            "set_manager",
            "set_look_in_access",
            "set_look_in_pause",
            "delete_all_data",
        }
    ),
    "circle_member": (),
    "system_agent": (),
}

_PERSON_AT_HOME_CHANGE_TYPES: tuple[str, ...] = (
    "remove_member",
    "set_look_in_pause",
    "set_away",
    "set_alert_preferences",
    "undo",
    "export_data",
    "set_camera_virtual_sensors",
)


@dataclass(frozen=True, slots=True)
class ValidatedChange:
    """One normalized change entry safe to hash and store as JSONB."""

    kind: str
    params: dict[str, object]

    def as_json(self) -> dict[str, object]:
        """Return the canonical JSON-compatible representation."""
        return {"type": self.kind, "params": dict(self.params)}


def allowed_change_types(role: SessionRole, is_person_at_home: bool = False) -> tuple[str, ...]:
    """Return access-level changes plus any permissions granted by the resident flag."""
    base_types = CHANGE_TYPES_BY_ROLE[role]
    if role == "system_agent" or not is_person_at_home:
        return base_types
    return tuple(
        kind for kind in _ALL_CHANGE_TYPES if kind in {*base_types, *_PERSON_AT_HOME_CHANGE_TYPES}
    )


def validate_change_batch(
    role: SessionRole,
    changes: Sequence[Mapping[str, object]],
    *,
    is_person_at_home: bool = False,
) -> tuple[ValidatedChange, ...]:
    """Validate and normalize one batch without touching persistence."""
    if not changes or len(changes) > 5:
        raise ChangeValidationError("A change batch must contain between one and five items")
    allowed = set(allowed_change_types(role, is_person_at_home))
    normalized: list[ValidatedChange] = []
    seen: set[str] = set()
    for entry in changes:
        if set(entry) != {"type", "params"}:
            raise ChangeValidationError("Each change must contain only type and params")
        kind = entry.get("type")
        params = entry.get("params")
        if not isinstance(kind, str) or kind not in CHANGE_FIELDS or kind not in allowed:
            raise ChangeValidationError("The requested change type is not allowed for this role")
        if kind in seen:
            raise ChangeValidationError("A batch cannot repeat a change type")
        if not isinstance(params, Mapping):
            raise ChangeValidationError("Each change must include a parameter object")
        normalized.append(
            ValidatedChange(
                kind, validate_change_parameters(kind, cast(Mapping[str, object], params))
            )
        )
        seen.add(kind)
    if "delete_all_data" in seen and len(seen) != 1:
        raise ChangeValidationError("delete_all_data must be the only change in its batch")
    if "set_camera_virtual_sensors" in seen and len(seen) != 1:
        raise ChangeValidationError("Camera virtual-sensor settings must be approved separately")
    if "set_camera_event_checks" in seen and len(seen) != 1:
        raise ChangeValidationError("Camera event checks must be approved separately")
    return tuple(normalized)


def validate_alexa_voice_change(
    role: SessionRole,
    change: Mapping[str, object],
    *,
    is_person_at_home: bool = False,
) -> ValidatedChange:
    """Validate only the low-risk voice changes available to an accepted resident."""
    if role == "system_agent" or not is_person_at_home:
        raise ChangeValidationError("Alexa voice changes require an accepted resident")
    if set(change) != {"type", "params"}:
        raise ChangeValidationError("A voice change must contain only type and params")
    kind, params = change.get("type"), change.get("params")
    allowed_voice_types = {"set_look_in_pause", "set_away", "set_daily_check_in"}
    if not isinstance(kind, str) or kind not in allowed_voice_types:
        raise ChangeValidationError("The requested voice change is not allowed")
    if not isinstance(params, Mapping):
        raise ChangeValidationError("A voice change must include a parameter object")
    return ValidatedChange(
        kind, validate_change_parameters(kind, cast(Mapping[str, object], params))
    )


def canonical_batch_hash(changes: Sequence[ValidatedChange]) -> str:
    """Hash a normalized batch with stable object-key ordering."""
    encoded = json.dumps(
        [change.as_json() for change in changes],
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()
