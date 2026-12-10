"""Stable failures from emergency actions."""

from suresight_core.domain.errors import SureSightError


class EmergencyError(SureSightError):
    """An emergency action is invalid or not permitted."""
