"""Atomic per-home human-readable reference allocation."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from psycopg import Connection

RefKind = Literal["member", "device", "change", "check_in", "emergency"]

_REF_PREFIXES: dict[RefKind, str] = {
    "member": "m",
    "device": "cam",
    "change": "ch",
    "check_in": "ci",
    "emergency": "em",
}


def allocate_short_ref(
    connection: Connection[tuple[object, ...]],
    home_id: UUID,
    entity_kind: RefKind,
) -> str:
    """Atomically allocate the next short reference for a home and entity kind."""
    try:
        prefix = _REF_PREFIXES[entity_kind]
    except KeyError as error:
        raise ValueError(f"Unsupported short reference kind: {entity_kind}") from error

    row = connection.execute(
        """
        INSERT INTO app.home_ref_counters (home_id, entity_kind, next_val)
        VALUES (%s, %s, 2)
        ON CONFLICT (home_id, entity_kind)
        DO UPDATE SET next_val = app.home_ref_counters.next_val + 1
        RETURNING next_val - 1
        """,
        (home_id, entity_kind),
    ).fetchone()
    if row is None:
        raise RuntimeError("Postgres did not return the allocated short reference value")
    sequence = row[0]
    if not isinstance(sequence, int):
        raise RuntimeError("Postgres returned a non-integer short reference value")
    return f"{prefix}-{sequence}"
