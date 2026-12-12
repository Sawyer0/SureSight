"""OpenSpec household-role-permissions: home setup keeps one matching holder."""

from __future__ import annotations

from psycopg import Connection

from factories import create_home


def test_home_creation_persists_exactly_one_matching_accepted_holder(
    tier1a_connection: Connection[tuple[object, ...]],
) -> None:
    """Home setup writes the unique accepted holder that matches its owner."""
    home = create_home(tier1a_connection, home_name="Household role lifecycle")

    assert tier1a_connection.execute(
        """SELECT count(*), count(*) FILTER (WHERE member.user_id = home.holder_user_id)
           FROM app.homes AS home
           JOIN app.members AS member ON member.home_id = home.id
           WHERE home.id = %s AND member.role = 'holder'
             AND member.invite_status = 'accepted'""",
        (home.home_id,),
    ).fetchone() == (1, 1)
