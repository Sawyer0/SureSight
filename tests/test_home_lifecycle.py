"""OpenSpec household-role-permissions: home setup keeps one matching holder."""

from __future__ import annotations

from psycopg import connect

from database_settings import DatabaseSettings
from factories import create_home


def test_home_creation_persists_exactly_one_matching_accepted_holder() -> None:
    """Home setup writes the unique accepted holder that matches its owner."""
    database_url = DatabaseSettings.load().database_url
    with connect(database_url) as connection:
        home = create_home(connection, home_name="Household role lifecycle")
    try:
        with connect(database_url) as connection:
            assert connection.execute(
                """SELECT count(*), count(*) FILTER (WHERE member.user_id = home.holder_user_id)
                   FROM app.homes AS home
                   JOIN app.members AS member ON member.home_id = home.id
                   WHERE home.id = %s AND member.role = 'holder'
                     AND member.invite_status = 'accepted'""",
                (home.home_id,),
            ).fetchone() == (1, 1)
    finally:
        with connect(database_url) as connection:
            connection.execute("DELETE FROM app.homes WHERE id = %s", (home.home_id,))
            connection.execute(
                "DELETE FROM app.users WHERE id IN (%s, %s)",
                (home.holder_user_id, home.resident_user_id),
            )
