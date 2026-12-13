"""Hourly Ring battery sampling and solar-health evaluation."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import cast
from urllib.parse import quote
from uuid import UUID
from zoneinfo import ZoneInfo

from psycopg import Connection
from services.worker.camera_job_queue import enqueue_once
from services.worker.settings import Settings

from suresight_core.alexa.camera_health import refresh_camera_watching
from suresight_core.jobs.job_records import WorkerJob
from suresight_core.ring.client import RingClient
from suresight_core.ring.settings import RingSettings
from suresight_core.ring.webhook_followup_storage import provide_ring_auth
from suresight_core.weather.nws_alerts import NWS_API_ROOT, JsonGetter, fetch_grid_point, get_json

RingJsonRequest = Callable[[UUID, str], Mapping[str, object]]
_LOW_BATTERY_THRESHOLD = 20
_BATTERY_RECOVERY_THRESHOLD = 25
_SOLAR_EVALUATION_CEILING = 80
_NEGATIVE_SOLAR_DAYS = 3
logger = logging.getLogger(__name__)


def battery_fault_after_sample(currently_active: bool, battery_pct: int) -> bool:
    """Apply the battery opening threshold and recovery hysteresis."""
    if not 0 <= battery_pct <= 100:
        raise ValueError("Battery percentage must be between 0 and 100")
    if battery_pct <= _LOW_BATTERY_THRESHOLD:
        return True
    if battery_pct >= _BATTERY_RECOVERY_THRESHOLD:
        return False
    return currently_active


def solar_fault_after_daily_net(
    currently_active: bool,
    battery_pct: int,
    daily_nets: tuple[tuple[date, int], ...],
    *,
    is_solar: bool,
    evaluated: bool,
) -> bool:
    """Apply the three-consecutive-day rule without judging incomplete samples."""
    if not is_solar:
        return False
    if not evaluated or battery_pct >= _SOLAR_EVALUATION_CEILING:
        return currently_active
    if len(daily_nets) != _NEGATIVE_SOLAR_DAYS:
        return currently_active
    latest_date = daily_nets[0][0]
    expected_dates = tuple(latest_date - timedelta(days=offset) for offset in range(3))
    return tuple(day for day, _ in daily_nets) == expected_dates and all(
        net_pct < 0 for _, net_pct in daily_nets
    )


def reconcile_battery_solar_jobs(
    connection: Connection[tuple[object, ...]], now: datetime, *, enabled: bool = False
) -> int:
    """Schedule one hourly battery sample job per active Ring home with cameras."""
    _require_utc(now)
    if not enabled:
        return 0
    homes = connection.execute(
        """SELECT DISTINCT device.home_id
           FROM app.devices AS device
           JOIN app.ring_links AS link ON link.home_id = device.home_id AND link.status = 'active'
           WHERE device.is_camera IS TRUE
             AND (device.power_source = 'battery' OR device.is_solar IS TRUE)
           ORDER BY device.home_id"""
    ).fetchall()
    hour_bucket = int(now.timestamp()) // 3600
    inserted = 0
    for (home_id,) in homes:
        if not isinstance(home_id, UUID):
            raise RuntimeError("Postgres returned an invalid battery-sample home")
        inserted += enqueue_once(
            connection,
            kind="battery_solar_sample",
            home_id=home_id,
            payload={"hour_bucket": hour_bucket},
            run_at=now,
            idempotency_key=f"battery-solar:{home_id}:{hour_bucket}",
        )
    return inserted


def dispatch_battery_solar_sample(
    connection: Connection[tuple[object, ...]],
    job: WorkerJob,
    now: datetime,
    settings: Settings,
    ring_settings: RingSettings,
    *,
    ring_request: RingJsonRequest | None = None,
    weather_getter: JsonGetter = get_json,
) -> dict[str, object]:
    """Sample linked camera batteries and update battery/solar Watching faults."""
    _require_utc(now)
    if job.home_id is None:
        raise ValueError("Battery sample job has no home")
    if not settings.battery_health_sampling_enabled:
        return {"status": "skipped_battery_sampling_disabled"}
    cameras = _load_sample_cameras(connection, job.home_id, now)
    if not cameras:
        return {"status": "skipped_no_battery_cameras"}
    supported_cameras, unsupported_count = _load_supported_sample_cameras(
        cameras, settings, ring_settings, job.request_id, ring_request
    )
    if not supported_cameras:
        return {
            "status": "skipped_battery_capability_unavailable",
            "cameras_skipped": unsupported_count,
        }
    weather: tuple[bool, float] | None = None
    weather_unavailable = False
    if any(camera.is_solar for camera, _response in supported_cameras):
        try:
            weather = current_hourly_weather(
                next(camera for camera, _response in supported_cameras if camera.is_solar),
                settings,
                now,
                weather_getter,
            )
        except (RuntimeError, ValueError) as error:
            weather_unavailable = True
            logger.warning(
                "battery_solar_weather_unavailable",
                extra={
                    "event": "battery_solar_weather_unavailable",
                    "reason": type(error).__name__,
                },
            )
    sample_count = 0
    solar_count = 0
    for camera, response in supported_cameras:
        percentage = battery_percentage_from_response(response)
        is_daytime, outdoor_temperature = (
            weather if camera.is_solar and weather is not None else (None, None)
        )
        with connection.transaction():
            _record_battery_sample(
                connection,
                camera,
                percentage,
                is_daytime,
                outdoor_temperature,
                now,
            )
            if camera.is_solar:
                solar_finalized = False
                if weather is not None:
                    solar_finalized = _finalize_previous_solar_day(connection, camera, now)
                    solar_count += int(solar_finalized)
            else:
                solar_finalized = False
            _update_camera_faults(
                connection,
                camera,
                percentage,
                now,
                solar_finalized=solar_finalized,
            )
            refresh_camera_watching(
                connection,
                camera.home_id,
                camera.device_id,
                now,
                job.request_id,
            )
        sample_count += 1
    return {
        "status": "sampled_weather_unavailable" if weather_unavailable else "sampled",
        "cameras_sampled": sample_count,
        "cameras_skipped": unsupported_count,
        "solar_days_finalized": solar_count,
        "solar_weather_available": not weather_unavailable,
    }


def _load_supported_sample_cameras(
    cameras: tuple[SampleCamera, ...],
    settings: Settings,
    ring_settings: RingSettings,
    request_id: str,
    ring_request: RingJsonRequest | None,
) -> tuple[tuple[tuple[SampleCamera, Mapping[str, object]], ...], int]:
    supported: list[tuple[SampleCamera, Mapping[str, object]]] = []
    unsupported_count = 0
    for camera in cameras:
        response = _fetch_battery_status(camera, settings, ring_settings, request_id, ring_request)
        if battery_status_supported(response):
            supported.append((camera, response))
            continue
        unsupported_count += 1
        logger.info(
            "battery_health_capability_unavailable",
            extra={
                "event": "battery_health_capability_unavailable",
                "device_id": str(camera.device_id),
            },
        )
    return tuple(supported), unsupported_count


def _fetch_battery_status(
    camera: SampleCamera,
    settings: Settings,
    ring_settings: RingSettings,
    request_id: str,
    ring_request: RingJsonRequest | None,
) -> Mapping[str, object]:
    if ring_request is not None:
        return ring_request(camera.link_id, camera.ring_device_id)
    return _ring_status(
        settings.database_url,
        ring_settings,
        camera.link_id,
        camera.ring_device_id,
        request_id,
    )


def _update_camera_faults(
    connection: Connection[tuple[object, ...]],
    camera: SampleCamera,
    battery_pct: int,
    now: datetime,
    *,
    solar_finalized: bool,
) -> None:
    current_battery = connection.execute(
        "SELECT battery_fault_active FROM app.devices WHERE id = %s FOR UPDATE",
        (camera.device_id,),
    ).fetchone()
    if current_battery is None or type(current_battery[0]) is not bool:
        raise RuntimeError("Postgres returned an invalid battery fault state")
    battery_fault = battery_fault_after_sample(current_battery[0], battery_pct)
    current_solar = connection.execute(
        "SELECT solar_fault_active FROM app.devices WHERE id = %s FOR UPDATE",
        (camera.device_id,),
    ).fetchone()
    if current_solar is None or type(current_solar[0]) is not bool:
        raise RuntimeError("Postgres returned an invalid solar fault state")
    solar_fault = current_solar[0]
    solar_nets: tuple[tuple[date, int], ...] = ()
    if camera.is_solar:
        if solar_finalized:
            solar_row = connection.execute(
                """SELECT local_date, net_pct FROM app.device_solar_daily_nets
                   WHERE device_id = %s ORDER BY local_date DESC LIMIT 3""",
                (camera.device_id,),
            ).fetchall()
            parsed: list[tuple[date, int]] = []
            for local_date, net_pct in solar_row:
                if not isinstance(local_date, date) or not isinstance(net_pct, int):
                    raise RuntimeError("Postgres returned an invalid solar daily net")
                parsed.append((local_date, net_pct))
            solar_nets = tuple(parsed)
        solar_fault = solar_fault_after_daily_net(
            solar_fault,
            battery_pct,
            solar_nets,
            is_solar=True,
            evaluated=solar_finalized,
        )
    else:
        solar_fault = solar_fault_after_daily_net(
            solar_fault,
            battery_pct,
            solar_nets,
            is_solar=False,
            evaluated=solar_finalized,
        )
    connection.execute(
        """UPDATE app.devices SET battery_pct = %s, battery_fault_active = %s,
                  solar_fault_active = %s, updated_at = %s
           WHERE home_id = %s AND id = %s""",
        (battery_pct, battery_fault, solar_fault, now, camera.home_id, camera.device_id),
    )


def _record_battery_sample(
    connection: Connection[tuple[object, ...]],
    camera: SampleCamera,
    battery_pct: int,
    is_daytime: bool | None,
    outdoor_temperature_c: float | None,
    now: datetime,
) -> None:
    connection.execute(
        """INSERT INTO app.device_battery_samples
             (home_id, device_id, battery_pct, sampled_at, is_daytime, outdoor_temperature_c)
           VALUES (%s, %s, %s, %s, %s, %s)""",
        (
            camera.home_id,
            camera.device_id,
            battery_pct,
            now,
            is_daytime,
            outdoor_temperature_c,
        ),
    )


def _finalize_previous_solar_day(
    connection: Connection[tuple[object, ...]],
    camera: SampleCamera,
    now: datetime,
) -> bool:
    timezone = ZoneInfo(camera.timezone)
    completed_date = now.astimezone(timezone).date() - timedelta(days=1)
    day_start = datetime.combine(completed_date, time.min, tzinfo=timezone).astimezone(UTC)
    day_end = datetime.combine(
        completed_date + timedelta(days=1), time.min, tzinfo=timezone
    ).astimezone(UTC)
    samples = connection.execute(
        """SELECT battery_pct, is_daytime, outdoor_temperature_c
           FROM app.device_battery_samples
           WHERE home_id = %s AND device_id = %s AND sampled_at >= %s AND sampled_at < %s
           ORDER BY sampled_at""",
        (camera.home_id, camera.device_id, day_start, day_end),
    ).fetchall()
    daytime: list[int] = []
    overnight: list[int] = []
    overnight_drain = 0
    previous_overnight_battery: int | None = None
    daytime_below_freezing = False
    for battery_pct, is_daytime, outdoor_temperature in samples:
        if not isinstance(battery_pct, int):
            raise RuntimeError("Postgres returned invalid hourly solar sample data")
        if type(is_daytime) is not bool or outdoor_temperature is None:
            return False
        if not isinstance(outdoor_temperature, (int, float, Decimal)):
            raise RuntimeError("Postgres returned invalid hourly solar temperature data")
        if is_daytime:
            daytime.append(battery_pct)
            previous_overnight_battery = None
            if float(outdoor_temperature) < 0:
                daytime_below_freezing = True
        else:
            overnight.append(battery_pct)
            if previous_overnight_battery is not None:
                overnight_drain += previous_overnight_battery - battery_pct
            previous_overnight_battery = battery_pct
    if len(daytime) < 2 or len(overnight) < 2:
        return False
    end_battery = connection.execute(
        """SELECT battery_pct FROM app.device_battery_samples
           WHERE home_id = %s AND device_id = %s AND sampled_at >= %s AND sampled_at < %s
           ORDER BY sampled_at DESC LIMIT 1""",
        (camera.home_id, camera.device_id, day_start, day_end),
    ).fetchone()
    if end_battery is None or not isinstance(end_battery[0], int):
        raise RuntimeError("Postgres returned no end-of-day battery sample")
    daytime_gain = daytime[-1] - daytime[0]
    net_pct = daytime_gain - overnight_drain
    connection.execute(
        """INSERT INTO app.device_solar_daily_nets
             (home_id, device_id, local_date, daytime_gain, overnight_drain,
              net_pct, end_battery_pct, below_freezing)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
           ON CONFLICT (device_id, local_date) DO UPDATE SET
             daytime_gain = EXCLUDED.daytime_gain,
             overnight_drain = EXCLUDED.overnight_drain,
             net_pct = EXCLUDED.net_pct,
             end_battery_pct = EXCLUDED.end_battery_pct,
             below_freezing = EXCLUDED.below_freezing""",
        (
            camera.home_id,
            camera.device_id,
            completed_date,
            daytime_gain,
            overnight_drain,
            net_pct,
            end_battery[0],
            daytime_below_freezing,
        ),
    )
    return True


def _load_sample_cameras(
    connection: Connection[tuple[object, ...]], home_id: UUID, now: datetime
) -> tuple[SampleCamera, ...]:
    rows = connection.execute(
        """SELECT device.id, device.ring_device_id, device.is_solar,
                  link.id, home.timezone, home.weather_latitude, home.weather_longitude
           FROM app.devices AS device
           JOIN app.homes AS home ON home.id = device.home_id
           JOIN app.ring_links AS link ON link.home_id = device.home_id AND link.status = 'active'
           JOIN app.ring_device_coverage AS coverage
             ON coverage.device_id = device.id AND coverage.home_id = device.home_id
            AND coverage.coverage_status IN ('active', 'trialing')
            AND coverage.refreshed_at >= %s - INTERVAL '24 hours'
            AND coverage.refreshed_at <= %s
           WHERE device.home_id = %s
             AND device.is_camera IS TRUE
             AND (device.power_source = 'battery' OR device.is_solar IS TRUE)
           ORDER BY device.id""",
        (now, now, home_id),
    ).fetchall()
    cameras: list[SampleCamera] = []
    for row in rows:
        device_id, ring_device_id, is_solar, link_id, timezone, latitude, longitude = row
        if (
            not isinstance(device_id, UUID)
            or not isinstance(ring_device_id, str)
            or not ring_device_id
            or type(is_solar) is not bool
            or not isinstance(link_id, UUID)
            or not isinstance(timezone, str)
        ):
            raise RuntimeError("Postgres returned invalid battery-sample camera fields")
        cameras.append(
            SampleCamera(
                home_id,
                device_id,
                ring_device_id,
                is_solar,
                link_id,
                timezone,
                float(latitude) if isinstance(latitude, (int, float)) else None,
                float(longitude) if isinstance(longitude, (int, float)) else None,
            )
        )
    return tuple(cameras)


def current_hourly_weather(
    camera: SampleCamera,
    settings: Settings,
    now: datetime,
    getter: JsonGetter,
) -> tuple[bool, float]:
    if camera.latitude is None or camera.longitude is None:
        raise ValueError("Solar health checks require a configured home weather location")
    point = fetch_grid_point(camera.latitude, camera.longitude, settings.weather_user_agent, getter)
    url = (
        f"{NWS_API_ROOT}/gridpoints/{quote(point.office, safe='')}/"
        f"{point.x},{point.y}/forecast/hourly"
    )
    payload = (
        get_json(url, settings.weather_user_agent, feature_flags=("forecast_temperature_qv",))
        if getter is get_json
        else getter(url, settings.weather_user_agent)
    )
    properties = _mapping(payload.get("properties"), "hourly forecast properties")
    periods = properties.get("periods")
    if not isinstance(periods, list):
        raise RuntimeError("NWS hourly forecast is missing periods")
    for raw_period in cast(list[object], periods):
        period = _mapping(raw_period, "hourly forecast period")
        start = _datetime_value(period.get("startTime"), "startTime")
        end = _datetime_value(period.get("endTime"), "endTime")
        daytime = period.get("isDaytime")
        temperature = _mapping(period.get("temperature"), "hourly temperature")
        temperature_value = temperature.get("value")
        unit_code = temperature.get("unitCode")
        if not isinstance(daytime, bool) or not isinstance(temperature_value, (int, float)):
            raise RuntimeError("NWS hourly forecast has invalid daylight or temperature data")
        if unit_code != "wmoUnit:degC":
            raise RuntimeError("NWS hourly forecast temperature is not expressed in Celsius")
        if start <= now < end:
            return daytime, float(temperature_value)
    raise RuntimeError("NWS hourly forecast has no period covering the sample time")


def _ring_status(
    database_url: str,
    ring_settings: RingSettings,
    link_id: UUID,
    ring_device_id: str,
    request_id: str,
) -> Mapping[str, object]:
    client = RingClient(
        ring_settings,
        link_id,
        lambda requested_id: provide_ring_auth(
            database_url,
            ring_settings,
            requested_id,
            request_id,
            None,
        ),
    )
    response = client.request_json("GET", f"/v1/devices/{quote(ring_device_id, safe='')}/status")
    if not isinstance(response, Mapping):
        raise RuntimeError("Ring battery status response is not an object")
    return cast(Mapping[str, object], response)


def battery_status_supported(response: Mapping[str, object]) -> bool:
    """Return true only when Ring explicitly confirms battery status support."""
    data = _mapping(response.get("data"), "device status data")
    attributes = _mapping(data.get("attributes"), "device status attributes")
    battery_status = _mapping(attributes.get("battery_status"), "battery_status")
    return battery_status.get("supported") is True


def battery_percentage_from_response(response: Mapping[str, object]) -> int:
    data = _mapping(response.get("data"), "device status data")
    attributes = _mapping(data.get("attributes"), "device status attributes")
    battery_status = _mapping(attributes.get("battery_status"), "battery_status")
    if battery_status.get("supported") is not True:
        raise RuntimeError("Ring battery_status.supported is not true")
    percentage = battery_status.get("percentage")
    if (
        not isinstance(percentage, int)
        or isinstance(percentage, bool)
        or not 0 <= percentage <= 100
    ):
        raise RuntimeError("Ring battery_status.percentage is invalid")
    return percentage


def _mapping(value: object, field: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise RuntimeError(f"Provider response is missing {field}")
    return cast(Mapping[str, object], value)


def _datetime_value(value: object, field: str) -> datetime:
    if not isinstance(value, str):
        raise RuntimeError(f"NWS hourly forecast is missing {field}")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise RuntimeError(f"NWS hourly forecast has invalid {field}") from error
    if parsed.tzinfo is None:
        raise RuntimeError(f"NWS hourly forecast {field} has no timezone")
    return parsed.astimezone(UTC)


def _require_utc(value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValueError("now must be a timezone-aware UTC timestamp")


@dataclass(frozen=True, slots=True)
class SampleCamera:
    home_id: UUID
    device_id: UUID
    ring_device_id: str
    is_solar: bool
    link_id: UUID
    timezone: str
    latitude: float | None
    longitude: float | None
