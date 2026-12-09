"""Errors raised while validating V1 change contracts."""

from __future__ import annotations

from suresight_core.domain.errors import SureSightError


class ChangeValidationError(SureSightError):
    """A V1 change is not in the caller's allowlist or has invalid parameters."""

    def __init__(self, message: str) -> None:
        """Create a stable validation error without echoing sensitive values."""
        super().__init__("VALIDATION", message)
