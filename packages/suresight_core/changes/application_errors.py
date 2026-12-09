"""Application failures and immutable audit references."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from suresight_core.domain.errors import SureSightError


class ChangeApplicationError(SureSightError):
    """A confirmed change cannot be applied or reversed safely."""

    def __init__(self, code: str, message: str) -> None:
        """Create a stable domain error for a failed target mutation."""
        super().__init__(code, message)


@dataclass(frozen=True, slots=True)
class AppliedChange:
    """Immutable audit reference returned after a batch is applied."""

    id: UUID
    short_ref: str
    change_type: str
