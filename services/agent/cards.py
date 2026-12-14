"""Typed response cards emitted to the companion chat UI."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class CameraLookCard(BaseModel):
    """A camera observation with optional short-lived delivered media link."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["camera_look"]
    message: str = Field(min_length=1, max_length=2000)
    status: Literal["clear", "unclear", "camera_moved", "camera_cant_see"]
    media_url: str | None = None


AgentCard = CameraLookCard


class AgentCardOutput(BaseModel):
    """Model-facing envelope converted into the narrower UI card variants."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["camera_look"]
    message: str = Field(min_length=1, max_length=2000)
    status: Literal[
        "clear",
        "unclear",
        "camera_moved",
        "camera_cant_see",
    ]
    media_url: str | None = None
