"""Machine-readable errors shared by SureSight domain and core packages."""

from __future__ import annotations


class SureSightError(Exception):
    """Base error carrying a stable machine-readable code."""

    def __init__(self, code: str, message: str) -> None:
        """Create a coded domain error with a user-safe message."""
        super().__init__(message)
        self.code = code
