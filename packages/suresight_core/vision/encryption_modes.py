"""Media outcomes for camera encryption modes that prevent image access."""

from __future__ import annotations


def metadata_only_media_status(encryption_mode: str) -> str | None:
    """Return a user-safe fallback for modes with no readable Ring media."""
    if encryption_mode == "take":
        return "TAKE_METADATA_ONLY"
    if encryption_mode == "e2ee":
        return "E2EE_METADATA_ONLY"
    if encryption_mode == "none":
        return None
    raise ValueError("Camera encryption mode is not recognized")
