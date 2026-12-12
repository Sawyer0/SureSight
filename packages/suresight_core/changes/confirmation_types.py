"""Types for persisted human approval state and its transitions."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

from suresight_core.authz.session_tokens import MemberAccessRole
from suresight_core.domain.errors import SureSightError

ApprovalMode = Literal["caller_only", "multi_party"]

ApprovalChannel = Literal["app", "sms", "alexa"]

ConfirmationAction = Literal["accept", "decline"]

ConfirmationStatus = Literal["pending", "approved", "declined", "expired", "superseded", "applied"]


class ConfirmationError(SureSightError):
    """A confirmation does not exist or cannot make the requested transition."""

    def __init__(self, code: str, message: str) -> None:
        """Create a stable confirmation lifecycle error."""
        super().__init__(code, message)


@dataclass(frozen=True, slots=True)
class PendingConfirmation:
    """Persisted approval state locked for one transaction."""

    id: UUID
    home_id: UUID
    actor_member_id: UUID
    actor_user_id: UUID
    actor_role: MemberAccessRole
    actor_can_look_in: bool
    actor_is_person_at_home: bool
    elicitation_id: str
    langgraph_thread_id: str | None
    approval_mode: ApprovalMode
    channel: ApprovalChannel
    required_approver_ids: tuple[UUID, ...]
    approved_by_ids: tuple[UUID, ...]
    changes: tuple[dict[str, object], ...]
    batch_hash: str
    status: ConfirmationStatus
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class ConfirmationTransition:
    """Result of an approval transition performed inside the caller's transaction."""

    confirmation: PendingConfirmation
    ready_to_apply: bool
    changed: bool
