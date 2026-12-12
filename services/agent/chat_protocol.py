"""Trusted request model for internal chat turns."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from services.agent.resume import ResumeRequest

from suresight_core.authz.session_tokens import MemberAccessRole


class ChatTurnRequest(BaseModel):
    """Trusted internal chat envelope assembled by the authenticated API."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    user_id: UUID
    member_id: UUID
    home_id: UUID
    role: MemberAccessRole
    is_person_at_home: bool
    can_look_in: bool
    channel: Literal["app", "sms", "alexa"] = "app"
    request_id: str = Field(pattern=r"^[0-7][0-9A-HJKMNP-TV-Z]{25}$")
    thread_id: str = Field(min_length=1, max_length=254)
    message: str = Field(min_length=1, max_length=8000)
    superseded_confirmation: ResumeRequest | None = None

    def validate_ids(self) -> None:
        """Validate ULID request identity at this service boundary."""
        from suresight_core.jobs.ids import require_ulid

        require_ulid(self.request_id)
