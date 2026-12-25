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

_HOLDER_CHANGE_TYPES: tuple[str, ...] = (
    "set_look_in_pause",
    "set_away",
    "set_camera_checks",
    "set_camera_virtual_sensors",
    "set_alert_preferences",
    "set_package_wait_hours",
    "set_watch",
    "set_nightly_sweep",
    "set_storm_check",
)

CHANGE_TYPES_BY_ROLE: dict[SessionRole, tuple[str, ...]] = {
    "holder": _HOLDER_CHANGE_TYPES,
    "system_agent": (),
}


@dataclass(frozen=True, slots=True)
class ValidatedChange:
    """One normalized change entry safe to hash and store as JSONB."""

    kind: str
    params: dict[str, object]

    def as_json(self) -> dict[str, object]:
        """Return the canonical JSON-compatible representation."""
        return {"type": self.kind, "params": dict(self.params)}


def allowed_change_types(role: SessionRole, is_person_at_home: bool = False) -> tuple[str, ...]:
    """Return the caller-owned V1 setting changes available to a verified holder."""
    del is_person_at_home
    return CHANGE_TYPES_BY_ROLE[role]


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
) -> ValidatedChange:
    """Validate only the low-risk voice changes available to the verified holder."""
    if role != "holder":
        raise ChangeValidationError("Alexa voice changes require the verified account holder")
    if set(change) != {"type", "params"}:
        raise ChangeValidationError("A voice change must contain only type and params")
    kind, params = change.get("type"), change.get("params")
    allowed_voice_types = {"set_look_in_pause", "set_away"}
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
