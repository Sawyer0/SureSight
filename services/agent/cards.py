"""Typed response cards emitted to the companion chat UI."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field


class CheckInCard(BaseModel):
    """A check-in status presented to a household member."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["check_in"]
    message: str = Field(min_length=1, max_length=2000)
    status: Literal["okay", "due", "missed", "help", "unknown"]


class EmergencyCard(BaseModel):
    """An existing emergency record presented without claiming dispatch."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["emergency"]
    message: str = Field(min_length=1, max_length=2000)
    status: Literal["open", "claimed", "closed"]


class CameraLookCard(BaseModel):
    """A camera observation with optional short-lived delivered media link."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["camera_look"]
    message: str = Field(min_length=1, max_length=2000)
    status: Literal["clear", "unclear", "camera_moved", "camera_cant_see"]
    media_url: str | None = None


AgentCard = Annotated[
    CheckInCard | EmergencyCard | CameraLookCard,
    Field(discriminator="kind"),
]


class AgentCardOutput(BaseModel):
    """Model-facing envelope converted into the narrower UI card variants."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["check_in", "emergency", "camera_look"]
    message: str = Field(min_length=1, max_length=2000)
    status: Literal[
        "okay",
        "due",
        "missed",
        "help",
        "unknown",
        "open",
        "claimed",
        "closed",
        "clear",
        "unclear",
        "camera_moved",
        "camera_cant_see",
    ]
    media_url: str | None = None
