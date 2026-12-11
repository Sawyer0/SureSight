"""Postgres acceptance coverage for storm alert camera fan-out."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from psycopg import connect
from services.worker.storm_jobs import dispatch_storm_check
from services.worker.worker_metrics import WorkerMetrics

from camera_postgres_support import add_camera, camera_worker_settings
from database_settings import DatabaseSettings
from support_keys import SureSightTestKeys
from suresight_core.jobs.job_records import WorkerJob


def test_storm_check_uses_saved_location_cache_cooldown_and_severity(
    camera_consented_home: tuple[UUID, UUID, UUID],
    suresight_test_keys: SureSightTestKeys,
) -> None:
    home_id, *_ = camera_consented_home
    dsn = DatabaseSettings.load().database_url
    settings = camera_worker_settings(dsn, suresight_test_keys)
    with connect(dsn, autocommit=True, prepare_threshold=None) as connection:
        connection.execute(
            """UPDATE app.homes SET weather_latitude = 40.25, weather_longitude = -73.5,
                      storm_check_enabled = TRUE WHERE id = %s""",
            (home_id,),
        )
        add_camera(connection, home_id)
        now = datetime(2026, 12, 9, 15, tzinfo=UTC)
        worker_job = WorkerJob(
            id=999,
            home_id=home_id,
            kind="storm_check",
            payload={},
            attempts=1,
            max_attempts=3,
            request_id=f"storm-test-{uuid4()}",
            parent_job_id=None,
            pending_children=0,
        )
        severe = True
        urls: list[str] = []

        def getter(url: str, user_agent: str) -> Mapping[str, object]:
            assert user_agent == settings.weather_user_agent
            urls.append(url)
            if url.endswith("/points/40.25000,-73.50000"):
                return {"properties": {"gridId": "OKX", "gridX": 31, "gridY": 44}}
            if "/alerts/active?point=" in url and severe:
                return {
                    "features": [
                        {
                            "id": "urn:alert:severe-1",
                            "properties": {
                                "severity": "Severe",
                                "status": "Actual",
                                "event": "Severe Thunderstorm Warning",
                                "headline": "Severe storm",
                            },
                        }
                    ]
                }
            return {"features": []}

        first = dispatch_storm_check(
            connection,
            worker_job,
            now,
            settings.weather_user_agent,
            {},
            settings,
            WorkerMetrics(),
            getter,
        )
        assert first["status"] == "alert"
        assert connection.execute(
            """SELECT weather_grid_office, weather_grid_x, weather_grid_y
               FROM app.homes WHERE id = %s""",
            (home_id,),
        ).fetchone() == ("OKX", 31, 44)
        assert connection.execute(
            "SELECT count(*) FROM app.worker_jobs WHERE home_id = %s AND kind = 'camera_look'",
            (home_id,),
        ).fetchone() == (1,)
        assert urls == [
            "https://api.weather.gov/points/40.25000,-73.50000",
            "https://api.weather.gov/alerts/active?point=40.25000%2C-73.50000",
        ]

        cooldown = dispatch_storm_check(
            connection,
            worker_job,
            now + timedelta(hours=1),
            settings.weather_user_agent,
            {},
            settings,
            WorkerMetrics(),
            getter,
        )
        assert cooldown["status"] == "skipped_cooldown"
        assert len(urls) == 2

        severe = False
        clear = dispatch_storm_check(
            connection,
            worker_job,
            now + timedelta(hours=7),
            settings.weather_user_agent,
            {},
            settings,
            WorkerMetrics(),
            getter,
        )
        assert clear["status"] == "clear"
        assert len(urls) == 3
        assert connection.execute(
            "SELECT count(*) FROM app.worker_jobs WHERE home_id = %s AND kind = 'camera_look'",
            (home_id,),
        ).fetchone() == (1,)
