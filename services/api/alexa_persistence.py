"""Persist Alexa current-state reads."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from psycopg import Connection, connect
from services.api.settings import Settings


def run_database_action(
    settings: Settings,
    action: Callable[..., object],
    *arguments: object,
) -> object:
    """Open a bounded-time PgBouncer-safe connection and run one domain action."""
    with connect(
        settings.database_url,
        autocommit=True,
        prepare_threshold=None,
        connect_timeout=2,
    ) as connection:
        return action(connection, *arguments)


AlexaCurrentState = Literal["all_cameras_watching", "camera_needs_attention", "package_waiting"]


def read_alexa_current_state(
    connection: Connection[tuple[object, ...]], account_id: str, question: AlexaCurrentState
) -> str:
    """Speak only the current persisted state for the linked account holder."""
    home = connection.execute(
        """SELECT home.id, home.timezone
           FROM app.members AS member
           JOIN app.homes AS home ON home.id = member.home_id
           WHERE member.alexa_account_id = %s AND member.role = 'holder'
             AND member.invite_status = 'accepted'
             AND home.holder_user_id = member.user_id
           ORDER BY home.created_at, home.id LIMIT 1""",
        (account_id,),
    ).fetchone()
    if home is None or not isinstance(home[0], UUID) or not isinstance(home[1], str):
        raise ValueError("Alexa account is not linked to an accepted account holder")
    home_id = home[0]
    timezone_name = home[1]
    if question == "package_waiting":
        return _read_package_waiting(connection, home_id, timezone_name)
    cameras = _read_current_cameras(connection, home_id)
    if question == "all_cameras_watching":
        return _all_cameras_watching_answer(cameras)
    return _camera_attention_answer(cameras)


_AlexaCameraState = tuple[str, bool, int, bool]


def _read_current_cameras(
    connection: Connection[tuple[object, ...]], home_id: UUID
) -> list[_AlexaCameraState]:
    now = datetime.now(UTC)
    rows = connection.execute(
        """SELECT device.name, device.is_online, device.lens_strikes,
                  light.current_state
           FROM app.devices AS device
           JOIN app.ring_device_coverage AS coverage ON coverage.device_id = device.id
                AND coverage.home_id = device.home_id
                AND coverage.coverage_status IN ('trialing', 'active')
                AND coverage.refreshed_at >= %s
                AND coverage.refreshed_at <= %s
           LEFT JOIN app.alexa_virtual_sensors AS light
                ON light.home_id = device.home_id AND light.device_id = device.id
                AND light.sensor_kind = 'camera_needs_light'
           WHERE device.home_id = %s AND device.is_camera IS TRUE
           ORDER BY device.id""",
        (now - timedelta(hours=24), now, home_id),
    ).fetchall()
    cameras: list[_AlexaCameraState] = []
    for row in rows:
        if (
            not isinstance(row[0], str)
            or type(row[1]) is not bool
            or type(row[2]) is not int
            or row[3] not in {None, "DETECTED", "NOT_DETECTED"}
        ):
            raise RuntimeError("Postgres returned invalid current camera state for Alexa")
        cameras.append((row[0], row[1], row[2], row[3] == "NOT_DETECTED"))
    if not cameras:
        raise ValueError("Alexa camera state is unavailable")
    return cameras


def _all_cameras_watching_answer(cameras: list[_AlexaCameraState]) -> str:
    watching = sum(
        online and strikes < 2 and not needs_light for _, online, strikes, needs_light in cameras
    )
    if watching == len(cameras):
        return f"All {len(cameras)} cameras are watching."
    details = " ".join(
        f"The {name.lower()} camera is offline."
        if not online
        else f"The {name.lower()} camera needs attention."
        if strikes >= 2
        else f"The {name.lower()} camera needs light."
        for name, online, strikes, needs_light in cameras
        if not online or strikes >= 2 or needs_light
    )
    return f"{watching} of {len(cameras)} are watching. {details}"


def _camera_attention_answer(cameras: list[_AlexaCameraState]) -> str:
    attention = [camera for camera in cameras if not camera[1] or camera[2] >= 2 or camera[3]]
    if not attention:
        return "No cameras need attention right now."
    details: list[str] = []
    for name, online, strikes, needs_light in attention:
        if not online:
            details.append(f"The {name.lower()} camera is offline.")
        elif strikes >= 2:
            details.append(f"The {name.lower()} camera cannot see its view clearly.")
        elif needs_light:
            details.append(f"The {name.lower()} camera needs light.")
    return " ".join(details)


def _read_package_waiting(
    connection: Connection[tuple[object, ...]], home_id: UUID, timezone_name: str
) -> str:
    now = datetime.now(UTC)
    package_locations = _read_fresh_package_devices(connection, home_id, now)
    package = connection.execute(
        """SELECT sensor.current_state, sensor.last_changed_at
           FROM app.alexa_virtual_sensors AS sensor
           WHERE sensor.home_id = %s AND sensor.device_id IS NULL
             AND sensor.sensor_kind = 'package_waiting'
             AND EXISTS (
                 SELECT 1 FROM app.home_consents AS consent
                 WHERE consent.home_id = sensor.home_id
                   AND consent.purpose = 'virtual_sensors' AND consent.revoked_at IS NULL
             )""",
        (home_id,),
    ).fetchone()
    if package is None or package[0] not in {"DETECTED", "NOT_DETECTED"}:
        raise ValueError("Alexa package state is unavailable")
    is_waiting = package[0] == "NOT_DETECTED"
    if is_waiting != bool(package_locations):
        raise ValueError("Alexa Package Waiting state does not match its camera state")
    if not is_waiting:
        return "No package is waiting."
    if not isinstance(package[1], datetime) or package[1].tzinfo is None:
        raise RuntimeError("Postgres returned an invalid Package Waiting timestamp")
    local_time = package[1].astimezone(ZoneInfo(timezone_name)).strftime("%I:%M %p").lstrip("0")
    if len(package_locations) == 1:
        location = package_locations[0].lower()
        return f"Yes, a package has been waiting at the {location} since {local_time}."
    return f"Yes, a package has been waiting since {local_time}."


def _read_fresh_package_devices(
    connection: Connection[tuple[object, ...]], home_id: UUID, now: datetime
) -> list[str]:
    rows = connection.execute(
        """SELECT device.name, device.package_present, device.package_last_confirmed_at,
                  coverage.coverage_status, coverage.refreshed_at
           FROM app.devices AS device
           LEFT JOIN app.ring_device_coverage AS coverage
                ON coverage.device_id = device.id AND coverage.home_id = device.home_id
           WHERE device.home_id = %s AND device.is_camera IS TRUE
             AND device.package_watch_enabled IS TRUE
           ORDER BY device.id""",
        (home_id,),
    ).fetchall()
    if not rows:
        raise ValueError("Alexa package state is unavailable")
    package_locations: list[str] = []
    for row in rows:
        if (
            not isinstance(row[0], str)
            or type(row[1]) is not bool
            or not isinstance(row[2], datetime)
            or row[2].tzinfo is None
            or not isinstance(row[3], str)
            or not isinstance(row[4], datetime)
            or row[4].tzinfo is None
        ):
            raise RuntimeError("Postgres returned invalid covered Package Waiting state")
        confirmed_at = row[2].astimezone(UTC)
        refreshed_at = row[4].astimezone(UTC)
        if (
            row[3] not in {"active", "trialing"}
            or refreshed_at < now - timedelta(hours=24)
            or refreshed_at > now
            or confirmed_at < now - timedelta(hours=24)
            or confirmed_at > now
        ):
            raise ValueError("Alexa package state is stale or uncovered")
        if row[1]:
            package_locations.append(row[0])
    return package_locations


def response(text: str) -> dict[str, object]:
    """Build a privacy-safe plain-text Alexa response."""
    return {
        "version": "1.0",
        "response": {
            "outputSpeech": {"type": "PlainText", "text": text},
            "shouldEndSession": True,
        },
    }
