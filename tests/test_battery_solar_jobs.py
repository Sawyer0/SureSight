"""OpenSpec: alexa-virtual-sensors task 3.4 Battery & Solar requirements."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import cast
from uuid import UUID, uuid4

import pytest
from psycopg import Connection
from services.worker.battery_solar_jobs import (
    SampleCamera,
    _finalize_previous_solar_day,  # pyright: ignore[reportPrivateUsage]
    battery_fault_after_sample,
    battery_percentage_from_response,
    battery_status_supported,
    current_hourly_weather,
    dispatch_battery_solar_sample,
    solar_fault_after_daily_net,
)
from services.worker.settings import Settings

from ring_sandbox import RingVerificationTag, ring_behavior_suite
from support_keys import SureSightTestKeys
from suresight_core.jobs.job_records import WorkerJob
from suresight_core.ring.settings import RingSettings


def _settings(keys: SureSightTestKeys) -> Settings:
    return Settings(
        database_url="postgresql://local/test",
        app_alembic_head="035_camera_event_checks",
        weather_user_agent="SureSight/test",
    )


def test_battery_watching_thresholds_and_hysteresis() -> None:
    assert battery_fault_after_sample(False, 20) is True
    assert battery_fault_after_sample(False, 21) is False
    assert battery_fault_after_sample(True, 21) is True
    assert battery_fault_after_sample(True, 24) is True
    assert battery_fault_after_sample(True, 25) is False
    with pytest.raises(ValueError, match="between 0 and 100"):
        battery_fault_after_sample(False, 101)


def test_solar_fault_requires_three_consecutive_negative_days_below_eighty() -> None:
    three_negative = (
        (date(2026, 12, 3), -1),
        (date(2026, 12, 2), -2),
        (date(2026, 12, 1), -1),
    )
    assert (
        solar_fault_after_daily_net(False, 79, three_negative, is_solar=True, evaluated=True)
        is True
    )
    assert (
        solar_fault_after_daily_net(
            False,
            79,
            (three_negative[0], (date(2026, 12, 1), -1), (date(2026, 11, 30), -1)),
            is_solar=True,
            evaluated=True,
        )
        is False
    )
    assert (
        solar_fault_after_daily_net(True, 80, three_negative, is_solar=True, evaluated=True) is True
    )
    assert (
        solar_fault_after_daily_net(True, 79, three_negative, is_solar=True, evaluated=False)
        is True
    )
    assert (
        solar_fault_after_daily_net(True, 79, three_negative, is_solar=False, evaluated=True)
        is False
    )


def test_ring_battery_percentage_reads_documented_status_field() -> None:
    response = {"data": {"attributes": {"battery_status": {"supported": True, "percentage": 20}}}}
    assert battery_percentage_from_response(response) == 20
    assert battery_status_supported(response) is True
    unsupported_response = {
        "data": {"attributes": {"battery_status": {"supported": False, "percentage": 20}}}
    }
    assert battery_status_supported(unsupported_response) is False
    assert (
        battery_status_supported({"data": {"attributes": {"battery_status": {"percentage": 20}}}})
        is False
    )
    with pytest.raises(RuntimeError, match="supported is not true"):
        battery_percentage_from_response(unsupported_response)
    with pytest.raises(RuntimeError, match="percentage is invalid"):
        battery_percentage_from_response(
            {"data": {"attributes": {"battery_status": {"supported": True, "percentage": True}}}}
        )


def test_battery_sampling_is_disabled_by_default(
    suresight_test_keys: SureSightTestKeys,
) -> None:
    assert _settings(suresight_test_keys).battery_health_sampling_enabled is False


@ring_behavior_suite(RingVerificationTag.ASSUMED)
def test_disabled_battery_sampling_returns_without_database_or_ring_access(
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """Assumed: the disabled branch returns before any Ring client is constructed."""

    class NoQueryConnection:
        def execute(self, *_args: object, **_kwargs: object) -> None:
            raise AssertionError("disabled battery sampling must not query Postgres")

    job = WorkerJob(
        id=1,
        home_id=uuid4(),
        kind="battery_solar_sample",
        payload={},
        attempts=0,
        max_attempts=5,
        request_id="test-request",
        parent_job_id=None,
        pending_children=0,
    )
    result = dispatch_battery_solar_sample(
        cast(Connection[tuple[object, ...]], NoQueryConnection()),
        job,
        datetime(2026, 12, 1, tzinfo=UTC),
        _settings(suresight_test_keys),
        cast(RingSettings, object()),
    )
    assert result == {"status": "skipped_battery_sampling_disabled"}


@ring_behavior_suite(RingVerificationTag.ASSUMED)
def test_battery_health_selection_requires_current_camera_coverage(
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """Assumed: battery health jobs select cameras only when Ring coverage is current."""

    class NoCoveredCameras:
        query: str | None = None
        params: object = None

        def execute(self, query: str, params: object) -> NoCoveredCameras:
            self.query = query
            self.params = params
            return self

        def fetchall(self) -> list[tuple[object, ...]]:
            return []

    now = datetime(2026, 12, 12, tzinfo=UTC)
    connection = NoCoveredCameras()
    settings = _settings(suresight_test_keys).model_copy(
        update={"battery_health_sampling_enabled": True}
    )
    job = WorkerJob(
        id=2,
        home_id=uuid4(),
        kind="battery_solar_sample",
        payload={},
        attempts=0,
        max_attempts=5,
        request_id="coverage-selection",
        parent_job_id=None,
        pending_children=0,
    )

    result = dispatch_battery_solar_sample(
        cast(Connection[tuple[object, ...]], connection),
        job,
        now,
        settings,
        cast(RingSettings, object()),
    )

    assert result == {"status": "skipped_no_battery_cameras"}
    assert connection.query is not None and "ring_device_coverage" in connection.query
    assert connection.params == (now, now, job.home_id)


def test_solar_daily_net_uses_directional_daytime_change() -> None:
    class SolarSamples:
        def __init__(self) -> None:
            self.insert_params: tuple[object, ...] | None = None

        def execute(self, query: str, params: object = None) -> SolarSamples:
            if "ORDER BY sampled_at DESC LIMIT 1" in query:
                return SolarSampleResult((65,))  # type: ignore[return-value]
            if "SELECT battery_pct, is_daytime" in query:
                return SolarSampleResult(
                    [
                        (80, True, 5.0),
                        (70, True, 5.0),
                        (70, False, 5.0),
                        (65, False, 5.0),
                    ]
                )  # type: ignore[return-value]
            self.insert_params = cast(tuple[object, ...], params)
            return self

    class SolarSampleResult:
        def __init__(self, rows: object) -> None:
            self.rows = rows

        def fetchall(self) -> list[tuple[object, ...]]:
            return cast(list[tuple[object, ...]], self.rows)

        def fetchone(self) -> tuple[object, ...] | None:
            return cast(tuple[object, ...], self.rows)

    connection = SolarSamples()
    camera = SampleCamera(uuid4(), uuid4(), "ring-id", True, uuid4(), "UTC", 40.0, -70.0)
    assert (
        _finalize_previous_solar_day(
            cast(Connection[tuple[object, ...]], connection),
            camera,
            datetime(2026, 12, 2, tzinfo=UTC),
        )
        is True
    )
    assert connection.insert_params is not None
    assert connection.insert_params[3:6] == (-10, 5, -15)


def test_solar_daily_net_sums_separate_overnight_periods() -> None:
    """OpenSpec alexa-virtual-sensors task 3.4: keep night periods separate."""

    class SolarSamples:
        def __init__(self) -> None:
            self.insert_params: tuple[object, ...] | None = None

        def execute(self, query: str, params: object = None) -> SolarSamples:
            if "ORDER BY sampled_at DESC LIMIT 1" in query:
                return SolarSampleResult((75,))  # type: ignore[return-value]
            if "SELECT battery_pct, is_daytime" in query:
                return SolarSampleResult(
                    [
                        (80, False, 5.0),
                        (77, False, 5.0),
                        (75, False, 5.0),
                        (75, True, 5.0),
                        (81, True, 5.0),
                        (81, False, 5.0),
                        (76, False, 5.0),
                    ]
                )  # type: ignore[return-value]
            self.insert_params = cast(tuple[object, ...], params)
            return self

    class SolarSampleResult:
        def __init__(self, rows: object) -> None:
            self.rows = rows

        def fetchall(self) -> list[tuple[object, ...]]:
            return cast(list[tuple[object, ...]], self.rows)

        def fetchone(self) -> tuple[object, ...] | None:
            return cast(tuple[object, ...], self.rows)

    connection = SolarSamples()
    camera = SampleCamera(uuid4(), uuid4(), "ring-id", True, uuid4(), "UTC", 40.0, -70.0)
    assert (
        _finalize_previous_solar_day(
            cast(Connection[tuple[object, ...]], connection),
            camera,
            datetime(2026, 12, 2, tzinfo=UTC),
        )
        is True
    )
    assert connection.insert_params is not None
    assert connection.insert_params[3:6] == (6, 10, -4)


def test_hourly_weather_uses_current_period_daytime_and_celsius(
    suresight_test_keys: SureSightTestKeys,
) -> None:
    now = datetime(2026, 12, 1, 15, tzinfo=UTC)
    camera = SampleCamera(uuid4(), uuid4(), "ring-id", True, uuid4(), "UTC", 40.0, -70.0)
    calls: list[str] = []

    def getter(url: str, _user_agent: str) -> dict[str, object]:
        calls.append(url)
        if "/points/" in url:
            return {"properties": {"gridId": "BOX", "gridX": 1, "gridY": 2}}
        return {
            "properties": {
                "periods": [
                    {
                        "startTime": "2026-12-01T14:00:00Z",
                        "endTime": "2026-12-01T16:00:00Z",
                        "isDaytime": False,
                        "temperature": {"value": -1, "unitCode": "wmoUnit:degC"},
                    }
                ]
            }
        }

    assert current_hourly_weather(camera, _settings(suresight_test_keys), now, getter) == (
        False,
        -1.0,
    )
    assert calls[-1].endswith("/gridpoints/BOX/1,2/forecast/hourly")


@pytest.mark.parametrize(
    "periods",
    [
        [],
        [
            {
                "startTime": "2026-12-01T14:00:00Z",
                "endTime": "2026-12-01T16:00:00Z",
                "isDaytime": False,
                "temperature": {"value": -1, "unitCode": "wmoUnit:degF"},
            }
        ],
        [
            {
                "startTime": "2026-12-01T14:00:00Z",
                "endTime": "2026-12-01T16:00:00Z",
                "isDaytime": "false",
                "temperature": {"value": -1, "unitCode": "wmoUnit:degC"},
            }
        ],
    ],
)
def test_hourly_weather_missing_or_invalid_period_fails_closed(
    periods: list[object],
    suresight_test_keys: SureSightTestKeys,
) -> None:
    now = datetime(2026, 12, 1, 15, tzinfo=UTC)
    camera = SampleCamera(uuid4(), uuid4(), "ring-id", True, uuid4(), "UTC", 40.0, -70.0)

    def getter(url: str, _user_agent: str) -> dict[str, object]:
        if "/points/" in url:
            return {"properties": {"gridId": "BOX", "gridX": 1, "gridY": 2}}
        return {"properties": {"periods": periods}}

    with pytest.raises(RuntimeError):
        current_hourly_weather(camera, _settings(suresight_test_keys), now, getter)


def test_refresh_watching_preserves_each_active_fault_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import services.worker.battery_solar_jobs as jobs

    import suresight_core.alexa.camera_health as camera_health

    class FakeConnection:
        def __init__(self) -> None:
            self.calls: list[tuple[str, object]] = []

        def execute(self, query: str, params: object = None) -> FakeConnection:
            self.calls.append((query, params))
            return self

        def fetchone(self) -> tuple[object, ...]:
            return (False, 3, True, True) if "SELECT is_online" in self.calls[-1][0] else (True,)

    connection = FakeConnection()
    states: list[str] = []

    def capture_sensor_update(
        _connection: Connection[tuple[object, ...]],
        *,
        home_id: UUID,
        sensor_kind: str,
        state: str,
        now: datetime,
        device_id: UUID | None = None,
        request_id: str | None = None,
    ) -> bool:
        del home_id, device_id, sensor_kind, now, request_id
        states.append(state)
        return True

    monkeypatch.setattr(camera_health, "update_virtual_sensor", capture_sensor_update)

    def ignore_open_alert(_connection: Connection[tuple[object, ...]], **_kwargs: object) -> UUID:
        return uuid4()

    def ignore_resolved_alert(
        _connection: Connection[tuple[object, ...]], **_kwargs: object
    ) -> None:
        return None

    monkeypatch.setattr(camera_health, "open_condition_alert", ignore_open_alert)
    monkeypatch.setattr(camera_health, "resolve_condition_alert", ignore_resolved_alert)
    now = datetime(2026, 12, 1, tzinfo=UTC)
    result = jobs.refresh_camera_watching(
        cast(Connection[tuple[object, ...]], connection), uuid4(), uuid4(), now
    )
    assert result is True
    reason_update = next(
        params for query, params in connection.calls if "watching_status_reason" in query
    )
    assert isinstance(reason_update, tuple)
    assert reason_update[0] == "camera_offline;camera_cannot_see;battery_low;too_cold_to_charge"
    assert any("device_solar_daily_nets" in query for query, _ in connection.calls)
    assert states == ["NOT_DETECTED"]
