"""Postgres acceptance coverage for nightly camera strike behavior."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from psycopg import connect

from camera_postgres_support import add_camera, finish_sweep_child
from database_settings import DatabaseSettings


def test_nightly_bad_frames_create_consent_gated_camera_dark_and_clear_resets(
    camera_consented_home: tuple[UUID, UUID, UUID],
) -> None:
    home_id, *_ = camera_consented_home
    worker_id = f"camera-test-{uuid4()}"
    start = datetime(2026, 12, 9, 23, tzinfo=UTC)
    with connect(
        DatabaseSettings.load().database_url, autocommit=True, prepare_threshold=None
    ) as connection:
        device_id = add_camera(connection, home_id)
        finish_sweep_child(
            connection,
            home_id,
            device_id,
            start,
            {"status": "CAMERA_CANT_SEE"},
            worker_id,
        )
        assert connection.execute(
            "SELECT lens_strikes FROM app.devices WHERE id = %s", (device_id,)
        ).fetchone() == (1,)
        assert connection.execute(
            "SELECT count(*) FROM app.check_ins WHERE home_id = %s AND kind = 'camera_dark'",
            (home_id,),
        ).fetchone() == (0,)

        second_night = start + timedelta(days=1)
        finish_sweep_child(
            connection,
            home_id,
            device_id,
            second_night,
            {"status": "CAMERA_MOVED"},
            worker_id,
        )
        dark_row = connection.execute(
            """SELECT id, scheduled_for FROM app.check_ins
               WHERE home_id = %s AND kind = 'camera_dark'""",
            (home_id,),
        ).fetchone()
        assert dark_row is not None
        assert dark_row[1] == second_night
        assert connection.execute(
            """SELECT run_at FROM app.worker_jobs WHERE home_id = %s AND kind = 'check_in_due'
               AND payload ->> 'check_in_id' = %s""",
            (home_id, str(dark_row[0])),
        ).fetchone() == (second_night + timedelta(minutes=15),)

        third_night = second_night + timedelta(days=1)
        finish_sweep_child(
            connection, home_id, device_id, third_night, {"status": "clear"}, worker_id
        )
        assert connection.execute(
            "SELECT lens_strikes FROM app.devices WHERE id = %s", (device_id,)
        ).fetchone() == (0,)
        finish_sweep_child(
            connection,
            home_id,
            device_id,
            third_night + timedelta(days=1),
            {"status": "CAMERA_CANT_SEE"},
            worker_id,
        )
        assert connection.execute(
            "SELECT lens_strikes FROM app.devices WHERE id = %s", (device_id,)
        ).fetchone() == (1,)


def test_failed_take_and_offline_nightly_results_do_not_strike(
    camera_consented_home: tuple[UUID, UUID, UUID],
) -> None:
    home_id, *_ = camera_consented_home
    worker_id = f"camera-test-{uuid4()}"
    start = datetime(2026, 12, 9, 23, tzinfo=UTC)
    with connect(
        DatabaseSettings.load().database_url, autocommit=True, prepare_threshold=None
    ) as connection:
        failed_id = add_camera(connection, home_id)
        take_id = add_camera(connection, home_id, take=True)
        offline_id = add_camera(connection, home_id, online=False)
        finish_sweep_child(
            connection,
            home_id,
            failed_id,
            start,
            {"status": "fetch_failed"},
            worker_id,
            "failed",
        )
        finish_sweep_child(
            connection,
            home_id,
            take_id,
            start + timedelta(days=1),
            {"status": "skipped_take_metadata_only"},
            worker_id,
            "skipped",
        )
        finish_sweep_child(
            connection,
            home_id,
            offline_id,
            start + timedelta(days=2),
            {"status": "skipped_offline_grace"},
            worker_id,
            "skipped",
        )
        strikes = connection.execute(
            "SELECT lens_strikes FROM app.devices WHERE id = ANY(%s)",
            ([failed_id, take_id, offline_id],),
        ).fetchall()
        assert strikes == [(0,), (0,), (0,)]
        assert connection.execute(
            "SELECT count(*) FROM app.check_ins WHERE home_id = %s AND kind = 'camera_dark'",
            (home_id,),
        ).fetchone() == (0,)
