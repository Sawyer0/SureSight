"""Stable failures from check-in operations."""

from suresight_core.domain.errors import SureSightError


class CheckInError(SureSightError):
    """A check-in operation is invalid or not permitted."""
