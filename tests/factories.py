"""Deterministic identifiers and row factories for isolated database tests."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID, uuid4

from psycopg import Connection


@dataclass(frozen=True, slots=True)
class HomeIdentity:
    """IDs for a home and its two initial users and members."""

    home_id: UUID
    holder_user_id: UUID
    resident_user_id: UUID
    holder_member_id: UUID
    resident_member_id: UUID

    @classmethod
    def create(cls) -> HomeIdentity:
        """Return an identity set whose values cannot collide with another test."""
        return cls(*(uuid4() for _ in range(5)))


def create_home(connection: Connection[object], *, home_name: str = "Test home") -> HomeIdentity:
    """Insert a home with a holder and resident into the current transaction."""
    identity = HomeIdentity.create()
    connection.execute(
        "INSERT INTO app.users (id) VALUES (%s), (%s)",
        (identity.holder_user_id, identity.resident_user_id),
    )
    connection.execute(
        """INSERT INTO app.homes (id, holder_user_id, name, timezone, checkin_days,
                   checkin_time_local)
           VALUES (%s, %s, %s, 'UTC', ARRAY[1,2,3,4,5,6,7], TIME '09:00')""",
        (identity.home_id, identity.holder_user_id, home_name),
    )
    connection.execute(
        """INSERT INTO app.members (id, home_id, user_id, short_ref, display_name,
                   role, is_person_at_home, invite_status, escalation_rank)
           VALUES (%s, %s, %s, %s, 'Holder', 'holder', FALSE, 'accepted', 1),
                  (%s, %s, %s, %s, 'Resident', 'circle_member', TRUE, 'accepted', NULL)""",
        (
            identity.holder_member_id,
            identity.home_id,
            identity.holder_user_id,
            f"holder-{identity.holder_member_id}",
            identity.resident_member_id,
            identity.home_id,
            identity.resident_user_id,
            f"resident-{identity.resident_member_id}",
        ),
    )
    return identity
