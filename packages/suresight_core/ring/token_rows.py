"""Read encrypted Ring-link token state from locked PostgreSQL rows."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from psycopg import Connection

from suresight_core.domain.errors import SureSightError


class RingLinkNotFoundError(SureSightError):
    """No Ring link exists for the requested id."""

    def __init__(self, message: str) -> None:
        super().__init__("RING_LINK_NOT_FOUND", message)


@dataclass(frozen=True, slots=True)
class RingLinkTokens:
    """Encrypted token state read while holding the ring_links row lock."""

    status: str
    access_token_enc: bytes | None
    refresh_token_enc: bytes | None
    key_version: int
    access_expires_at: datetime | None
    last_refreshed_at: datetime | None
    home_id: UUID


def load_locked_ring_link(
    connection: Connection[tuple[object, ...]],
    link_id: UUID,
) -> RingLinkTokens:
    """Read the current link fields while acquiring its transaction row lock."""
    row = connection.execute(
        """
        SELECT status, access_token_enc, refresh_token_enc, key_version,
               access_expires_at, last_refreshed_at, home_id
        FROM app.ring_links
        WHERE id = %s
        FOR UPDATE
        """,
        (link_id,),
    ).fetchone()
    if row is None:
        raise RingLinkNotFoundError("The Ring link does not exist")
    return RingLinkTokens(
        status=_require_string(row[0], "status"),
        access_token_enc=_require_optional_bytes(row[1], "access_token_enc"),
        refresh_token_enc=_require_optional_bytes(row[2], "refresh_token_enc"),
        key_version=_require_integer(row[3], "key_version"),
        access_expires_at=_require_optional_datetime(row[4], "access_expires_at"),
        last_refreshed_at=_require_optional_datetime(row[5], "last_refreshed_at"),
        home_id=_require_uuid(row[6], "home_id"),
    )


def _require_string(value: object, field: str) -> str:
    """Require a string value returned by Postgres."""
    if not isinstance(value, str):
        raise RuntimeError(f"Postgres returned an invalid {field} value")
    return value


def _require_integer(value: object, field: str) -> int:
    """Require an integer value returned by Postgres."""
    if not isinstance(value, int):
        raise RuntimeError(f"Postgres returned an invalid {field} value")
    return value


def _require_uuid(value: object, field: str) -> UUID:
    """Require a UUID value returned by Postgres."""
    if not isinstance(value, UUID):
        raise RuntimeError(f"Postgres returned an invalid {field} value")
    return value


def _require_optional_bytes(value: object, field: str) -> bytes | None:
    """Require an optional byte string returned by Postgres."""
    if value is None:
        return None
    if not isinstance(value, bytes):
        raise RuntimeError(f"Postgres returned an invalid {field} value")
    return value


def _require_optional_datetime(value: object, field: str) -> datetime | None:
    """Require an optional timestamp returned by Postgres."""
    if value is None:
        return None
    if not isinstance(value, datetime):
        raise RuntimeError(f"Postgres returned an invalid {field} value")
    return value
