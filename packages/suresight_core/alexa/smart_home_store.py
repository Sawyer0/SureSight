"""Encrypted Alexa Smart Home links and durable virtual sensor state."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal, cast
from uuid import UUID, uuid4

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from psycopg import Connection

from suresight_core.checkins.consent import virtual_sensor_consent_active
from suresight_core.jobs.worker_jobs import enqueue_worker_job
from suresight_core.ring.crypto import TokenKeyring

SensorKind = Literal[
    "camera_watching",
    "camera_needs_light",
    "all_cameras_watching",
    "package_waiting",
]
SensorState = Literal["DETECTED", "NOT_DETECTED"]
LwaTokenKind = Literal["access", "refresh"]
_NONCE_LENGTH = 12
_TAG_LENGTH = 16
CHANGE_REPORT_DEBOUNCE = timedelta(seconds=3)


@dataclass(frozen=True, slots=True)
class SmartHomeLink:
    """Decrypted Smart Home credentials read while holding the link row lock."""

    id: UUID
    home_id: UUID
    lwa_user_id: str
    access_token: str
    refresh_token: str
    access_expires_at: datetime
    event_gateway_url: str
    status: Literal["active", "broken"]


@dataclass(frozen=True, slots=True)
class VirtualSensor:
    """Publicly safe identity and current state for one Alexa endpoint."""

    id: UUID
    home_id: UUID
    device_id: UUID | None
    sensor_kind: SensorKind
    endpoint_id: str
    friendly_name: str
    current_state: SensorState
    last_changed_at: datetime
    last_reported_at: datetime | None


def encrypt_lwa_token(
    keyring: TokenKeyring,
    link_id: UUID,
    token_kind: LwaTokenKind,
    token: str,
) -> tuple[int, bytes]:
    """Encrypt an LWA token with link, kind, and key-version-bound AAD."""
    if not token:
        raise ValueError("A non-empty LWA token is required for encryption")
    version = keyring.current_version
    nonce = os.urandom(_NONCE_LENGTH)
    ciphertext = AESGCM(keyring.keys[version]).encrypt(
        nonce, token.encode("utf-8"), _associated_data(link_id, token_kind, version)
    )
    return version, nonce + ciphertext


def decrypt_lwa_token(
    keyring: TokenKeyring,
    link_id: UUID,
    token_kind: LwaTokenKind,
    key_version: int,
    envelope: bytes,
) -> str:
    """Authenticate and decrypt an LWA token stored for a Smart Home link."""
    key = keyring.keys.get(key_version)
    if key is None:
        raise ValueError("The stored Alexa token encryption key is unavailable")
    if len(envelope) < _NONCE_LENGTH + _TAG_LENGTH:
        raise ValueError("The stored Alexa token envelope is truncated")
    try:
        token = AESGCM(key).decrypt(
            envelope[:_NONCE_LENGTH],
            envelope[_NONCE_LENGTH:],
            _associated_data(link_id, token_kind, key_version),
        )
    except InvalidTag as error:
        raise ValueError("The stored Alexa token failed authentication") from error
    try:
        return token.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValueError("The stored Alexa token is not valid UTF-8") from error


def store_lwa_tokens(
    connection: Connection[tuple[object, ...]],
    *,
    home_id: UUID,
    lwa_user_id: str,
    access_token: str,
    refresh_token: str,
    expires_at: datetime,
    event_gateway_url: str,
    now: datetime,
    keyring: TokenKeyring,
) -> UUID:
    """Insert or rotate one home's LWA credentials as encrypted token envelopes."""
    _require_utc(now, "now")
    _require_utc(expires_at, "expires_at")
    if not lwa_user_id or not event_gateway_url:
        raise ValueError("LWA user ID and Event Gateway URL are required")
    home_row = connection.execute(
        "SELECT id FROM app.homes WHERE id = %s FOR UPDATE", (home_id,)
    ).fetchone()
    if home_row is None:
        raise ValueError("The Alexa Smart Home link home does not exist")
    existing = connection.execute(
        "SELECT id FROM app.alexa_smart_home_links WHERE home_id = %s FOR UPDATE",
        (home_id,),
    ).fetchone()
    link_id = _uuid(existing[0], "id") if existing is not None else uuid4()
    version, access_envelope = encrypt_lwa_token(keyring, link_id, "access", access_token)
    _, refresh_envelope = encrypt_lwa_token(keyring, link_id, "refresh", refresh_token)
    connection.execute(
        """INSERT INTO app.alexa_smart_home_links (
               id, home_id, lwa_user_id, access_token_enc, refresh_token_enc,
               key_version, access_expires_at, event_gateway_url, status, last_error, updated_at
           ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'active', NULL, %s)
           ON CONFLICT (home_id) DO UPDATE SET
               lwa_user_id = EXCLUDED.lwa_user_id,
               access_token_enc = EXCLUDED.access_token_enc,
               refresh_token_enc = EXCLUDED.refresh_token_enc,
               key_version = EXCLUDED.key_version,
               access_expires_at = EXCLUDED.access_expires_at,
               event_gateway_url = EXCLUDED.event_gateway_url,
               status = 'active', last_error = NULL, updated_at = EXCLUDED.updated_at""",
        (
            link_id,
            home_id,
            lwa_user_id,
            access_envelope,
            refresh_envelope,
            version,
            expires_at,
            event_gateway_url,
            now,
        ),
    )
    return link_id


def link_home_for_lwa_user(
    connection: Connection[tuple[object, ...]], lwa_user_id: str
) -> UUID | None:
    """Resolve a verified LWA profile ID to an accepted resident's home."""
    row = connection.execute(
        """SELECT home_id FROM app.members
           WHERE alexa_account_id = %s AND is_person_at_home IS TRUE
             AND invite_status = 'accepted'""",
        (lwa_user_id,),
    ).fetchone()
    if row is None:
        return None
    return _uuid(row[0], "home_id")


def load_locked_smart_home_link(
    connection: Connection[tuple[object, ...]], link_id: UUID, keyring: TokenKeyring
) -> SmartHomeLink:
    """Read and decrypt an active Smart Home link while acquiring its row lock."""
    row = connection.execute(
        """SELECT id, home_id, lwa_user_id, access_token_enc, refresh_token_enc,
                  key_version, access_expires_at, event_gateway_url, status
           FROM app.alexa_smart_home_links WHERE id = %s FOR UPDATE""",
        (link_id,),
    ).fetchone()
    if row is None:
        raise ValueError("The Alexa Smart Home link does not exist")
    stored_id = _uuid(row[0], "id")
    key_version = _integer(row[5], "key_version")
    status = _string(row[8], "status")
    if status not in {"active", "broken"}:
        raise RuntimeError("Postgres returned an invalid Smart Home link status")
    access_token = decrypt_lwa_token(
        keyring, stored_id, "access", key_version, _bytes(row[3], "access_token_enc")
    )
    refresh_token = decrypt_lwa_token(
        keyring, stored_id, "refresh", key_version, _bytes(row[4], "refresh_token_enc")
    )
    return SmartHomeLink(
        id=stored_id,
        home_id=_uuid(row[1], "home_id"),
        lwa_user_id=_string(row[2], "lwa_user_id"),
        access_token=access_token,
        refresh_token=refresh_token,
        access_expires_at=_datetime(row[6], "access_expires_at"),
        event_gateway_url=_string(row[7], "event_gateway_url"),
        status=cast(Literal["active", "broken"], status),
    )


def save_refreshed_lwa_tokens(
    connection: Connection[tuple[object, ...]],
    *,
    link_id: UUID,
    access_token: str,
    refresh_token: str,
    expires_at: datetime,
    now: datetime,
    keyring: TokenKeyring,
) -> None:
    """Replace encrypted tokens after a successful serialized LWA refresh."""
    _require_utc(now, "now")
    _require_utc(expires_at, "expires_at")
    version, access_envelope = encrypt_lwa_token(keyring, link_id, "access", access_token)
    _, refresh_envelope = encrypt_lwa_token(keyring, link_id, "refresh", refresh_token)
    connection.execute(
        """UPDATE app.alexa_smart_home_links
           SET access_token_enc = %s, refresh_token_enc = %s, key_version = %s,
               access_expires_at = %s, status = 'active', last_error = NULL, updated_at = %s
           WHERE id = %s""",
        (access_envelope, refresh_envelope, version, expires_at, now, link_id),
    )


def mark_smart_home_link_broken(
    connection: Connection[tuple[object, ...]], *, link_id: UUID, now: datetime
) -> None:
    """Record that LWA revoked a refresh token without storing provider response text."""
    _require_utc(now, "now")
    connection.execute(
        """UPDATE app.alexa_smart_home_links
           SET status = 'broken', last_error = 'invalid_grant', updated_at = %s
           WHERE id = %s""",
        (now, link_id),
    )


def ensure_virtual_sensors(
    connection: Connection[tuple[object, ...]], home_id: UUID, now: datetime
) -> tuple[VirtualSensor, ...]:
    """Create the stable 2-per-camera plus 2 home-wide endpoints for a home."""
    _require_utc(now, "now")
    home_row = connection.execute(
        "SELECT id FROM app.homes WHERE id = %s FOR UPDATE", (home_id,)
    ).fetchone()
    if home_row is None:
        raise ValueError("The Alexa virtual sensor home does not exist")
    camera_rows = connection.execute(
        "SELECT id, name FROM app.devices WHERE home_id = %s AND is_camera IS TRUE ORDER BY id",
        (home_id,),
    ).fetchall()
    for camera_row in camera_rows:
        device_id = _uuid(camera_row[0], "device_id")
        camera_name = _string(camera_row[1], "device_name")
        _ensure_sensor(
            connection,
            home_id=home_id,
            device_id=device_id,
            sensor_kind="camera_watching",
            friendly_name=f"{camera_name} Watching",
            now=now,
        )
        _ensure_sensor(
            connection,
            home_id=home_id,
            device_id=device_id,
            sensor_kind="camera_needs_light",
            friendly_name=f"{camera_name} Needs Light",
            now=now,
        )
    home_sensors: tuple[tuple[SensorKind, str], ...] = (
        ("all_cameras_watching", "All Cameras Watching"),
        ("package_waiting", "Package Waiting"),
    )
    for kind, name in home_sensors:
        _ensure_sensor(
            connection,
            home_id=home_id,
            device_id=None,
            sensor_kind=kind,
            friendly_name=name,
            now=now,
        )
    return list_virtual_sensors(connection, home_id)


def list_virtual_sensors(
    connection: Connection[tuple[object, ...]], home_id: UUID
) -> tuple[VirtualSensor, ...]:
    """Return every stored virtual sensor for a home in stable endpoint order."""
    rows = connection.execute(
        """SELECT id, home_id, device_id, sensor_kind, endpoint_id, friendly_name,
                  current_state, last_changed_at, last_reported_at
           FROM app.alexa_virtual_sensors AS sensor WHERE sensor.home_id = %s
             AND sensor.sensor_kind <> 'check_in_trigger'
             AND (sensor.device_id IS NULL OR EXISTS (
                 SELECT 1 FROM app.devices AS device
                 WHERE device.id = sensor.device_id AND device.is_camera IS TRUE
             ))
           ORDER BY device_id NULLS FIRST, sensor_kind, endpoint_id""",
        (home_id,),
    ).fetchall()
    return tuple(_sensor_from_row(row) for row in rows)


def get_virtual_sensor(
    connection: Connection[tuple[object, ...]], home_id: UUID, endpoint_id: str
) -> VirtualSensor | None:
    """Return a home-scoped endpoint by its Alexa endpoint ID."""
    row = connection.execute(
        """SELECT id, home_id, device_id, sensor_kind, endpoint_id, friendly_name,
                  current_state, last_changed_at, last_reported_at
           FROM app.alexa_virtual_sensors AS sensor
           WHERE sensor.home_id = %s AND sensor.endpoint_id = %s
             AND sensor.sensor_kind <> 'check_in_trigger'
             AND (sensor.device_id IS NULL OR EXISTS (
                 SELECT 1 FROM app.devices AS device
                 WHERE device.id = sensor.device_id AND device.is_camera IS TRUE
             ))""",
        (home_id, endpoint_id),
    ).fetchone()
    return _sensor_from_row(row) if row is not None else None


def update_virtual_sensor(
    connection: Connection[tuple[object, ...]],
    *,
    home_id: UUID,
    sensor_kind: SensorKind,
    state: SensorState,
    now: datetime,
    device_id: UUID | None = None,
    request_id: str | None = None,
) -> bool:
    """Persist a transition, queue its debounced report, and update the roll-up."""
    _require_utc(now, "now")
    if not virtual_sensor_consent_active(connection, home_id):
        return False
    ensure_virtual_sensors(connection, home_id, now)
    has_active_link = _home_has_active_link(connection, home_id)
    changed = _update_one_sensor(
        connection,
        home_id=home_id,
        device_id=device_id,
        sensor_kind=sensor_kind,
        state=state,
        now=now,
        request_id=request_id,
        enqueue_report=has_active_link,
    )
    if sensor_kind == "camera_watching" and changed:
        any_open = connection.execute(
            """SELECT EXISTS (
                   SELECT 1 FROM app.alexa_virtual_sensors
                   WHERE home_id = %s AND sensor_kind = 'camera_watching'
                     AND current_state = 'NOT_DETECTED'
                     AND EXISTS (
                         SELECT 1 FROM app.devices AS device
                         WHERE device.id = app.alexa_virtual_sensors.device_id
                           AND device.is_camera IS TRUE
                     )
               )""",
            (home_id,),
        ).fetchone()
        if any_open is None or type(any_open[0]) is not bool:
            raise RuntimeError("Postgres returned an invalid camera roll-up state")
        _update_one_sensor(
            connection,
            home_id=home_id,
            device_id=None,
            sensor_kind="all_cameras_watching",
            state="NOT_DETECTED" if any_open[0] else "DETECTED",
            now=now,
            request_id=request_id,
            enqueue_report=has_active_link,
        )
    return changed


def sensor_for_change_report(
    connection: Connection[tuple[object, ...]], sensor_id: UUID
) -> VirtualSensor | None:
    """Lock and read a sensor before the worker delivers its ChangeReport."""
    row = connection.execute(
        """SELECT id, home_id, device_id, sensor_kind, endpoint_id, friendly_name,
                  current_state, last_changed_at, last_reported_at
           FROM app.alexa_virtual_sensors WHERE id = %s FOR UPDATE""",
        (sensor_id,),
    ).fetchone()
    return _sensor_from_row(row) if row is not None else None


def smart_home_link_id_for_home(
    connection: Connection[tuple[object, ...]], home_id: UUID
) -> UUID | None:
    """Find the Smart Home credentials associated with one home."""
    row = connection.execute(
        "SELECT id FROM app.alexa_smart_home_links WHERE home_id = %s", (home_id,)
    ).fetchone()
    return _uuid(row[0], "link_id") if row is not None else None


def _home_has_active_link(connection: Connection[tuple[object, ...]], home_id: UUID) -> bool:
    """Return whether the home has a usable Smart Home account link."""
    row = connection.execute(
        """SELECT EXISTS (
               SELECT 1 FROM app.alexa_smart_home_links
               WHERE home_id = %s AND status = 'active'
           )""",
        (home_id,),
    ).fetchone()
    if row is None or type(row[0]) is not bool:
        raise RuntimeError("Postgres returned an invalid Smart Home link state")
    return row[0]


def mark_sensor_reported(
    connection: Connection[tuple[object, ...]], sensor_id: UUID, now: datetime
) -> None:
    """Persist the last successfully delivered report time."""
    _require_utc(now, "now")
    connection.execute(
        """UPDATE app.alexa_virtual_sensors
           SET last_reported_at = %s WHERE id = %s""",
        (now, sensor_id),
    )


def _ensure_sensor(
    connection: Connection[tuple[object, ...]],
    *,
    home_id: UUID,
    device_id: UUID | None,
    sensor_kind: SensorKind,
    friendly_name: str,
    now: datetime,
) -> None:
    row = connection.execute(
        """SELECT id FROM app.alexa_virtual_sensors
           WHERE home_id = %s AND sensor_kind = %s AND device_id IS NOT DISTINCT FROM %s""",
        (home_id, sensor_kind, device_id),
    ).fetchone()
    if row is not None:
        return
    sensor_id = uuid4()
    connection.execute(
        """INSERT INTO app.alexa_virtual_sensors (
               id, home_id, device_id, sensor_kind, endpoint_id, friendly_name,
               current_state, last_changed_at
           ) VALUES (%s, %s, %s, %s, %s, %s, 'DETECTED', %s)""",
        (
            sensor_id,
            home_id,
            device_id,
            sensor_kind,
            f"suresight-{sensor_id}",
            friendly_name,
            now,
        ),
    )


def _update_one_sensor(
    connection: Connection[tuple[object, ...]],
    *,
    home_id: UUID,
    device_id: UUID | None,
    sensor_kind: SensorKind,
    state: SensorState,
    now: datetime,
    request_id: str | None,
    enqueue_report: bool,
) -> bool:
    row = connection.execute(
        """SELECT id, current_state, last_reported_at
           FROM app.alexa_virtual_sensors
           WHERE home_id = %s AND sensor_kind = %s AND device_id IS NOT DISTINCT FROM %s
           FOR UPDATE""",
        (home_id, sensor_kind, device_id),
    ).fetchone()
    if row is None:
        raise ValueError(f"The {sensor_kind} Alexa virtual sensor is not registered")
    sensor_id = _uuid(row[0], "sensor_id")
    current_state = _string(row[1], "current_state")
    if current_state not in {"DETECTED", "NOT_DETECTED"}:
        raise RuntimeError("Postgres returned an invalid virtual sensor state")
    if request_id is not None:
        prior_transition = connection.execute(
            """SELECT EXISTS (
                   SELECT 1 FROM app.alexa_virtual_sensor_transitions
                   WHERE sensor_id = %s AND request_id = %s
               )""",
            (sensor_id, request_id),
        ).fetchone()
        if prior_transition is None or type(prior_transition[0]) is not bool:
            raise RuntimeError("Postgres returned an invalid sensor transition idempotency state")
        if prior_transition[0]:
            return False
    if current_state == state:
        return False
    reported_at = _optional_datetime(row[2], "last_reported_at")
    connection.execute(
        """UPDATE app.alexa_virtual_sensors
           SET current_state = %s, last_changed_at = %s WHERE id = %s""",
        (state, now, sensor_id),
    )
    connection.execute(
        """INSERT INTO app.alexa_virtual_sensor_transitions (
               id, home_id, sensor_id, request_id, from_state, to_state, occurred_at
           ) VALUES (%s, %s, %s, %s, %s, %s, %s)""",
        (uuid4(), home_id, sensor_id, request_id, current_state, state, now),
    )
    if enqueue_report:
        run_at = max(now, reported_at + CHANGE_REPORT_DEBOUNCE) if reported_at is not None else now
        enqueue_worker_job(
            connection,
            kind="alexa_change_report",
            home_id=home_id,
            payload={"sensor_id": str(sensor_id)},
            run_at=run_at,
            request_id=request_id,
            idempotency_key=f"alexa-change:{sensor_id}:{now.isoformat()}",
            ignore_duplicate_idempotency_key=True,
        )
    return True


def _sensor_from_row(row: tuple[object, ...]) -> VirtualSensor:
    """Convert a positional database row into validated sensor state."""
    kind = _string(row[3], "sensor_kind")
    state = _string(row[6], "current_state")
    if kind not in {
        "camera_watching",
        "camera_needs_light",
        "all_cameras_watching",
        "package_waiting",
    }:
        raise RuntimeError("Postgres returned an invalid virtual sensor kind")
    if state not in {"DETECTED", "NOT_DETECTED"}:
        raise RuntimeError("Postgres returned an invalid virtual sensor state")
    return VirtualSensor(
        id=_uuid(row[0], "id"),
        home_id=_uuid(row[1], "home_id"),
        device_id=_optional_uuid(row[2], "device_id"),
        sensor_kind=cast(SensorKind, kind),
        endpoint_id=_string(row[4], "endpoint_id"),
        friendly_name=_string(row[5], "friendly_name"),
        current_state=cast(SensorState, state),
        last_changed_at=_datetime(row[7], "last_changed_at"),
        last_reported_at=_optional_datetime(row[8], "last_reported_at"),
    )


def _associated_data(link_id: UUID, token_kind: LwaTokenKind, version: int) -> bytes:
    return f"suresight:alexa_smart_home:{link_id}:{token_kind}:{version}".encode("ascii")


def _require_utc(value: datetime, name: str) -> None:
    if value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValueError(f"{name} must be a timezone-aware UTC timestamp")


def _uuid(value: object, name: str) -> UUID:
    if not isinstance(value, UUID):
        raise RuntimeError(f"Postgres returned an invalid {name} value")
    return value


def _optional_uuid(value: object, name: str) -> UUID | None:
    return None if value is None else _uuid(value, name)


def _integer(value: object, name: str) -> int:
    if not isinstance(value, int):
        raise RuntimeError(f"Postgres returned an invalid {name} value")
    return value


def _string(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise RuntimeError(f"Postgres returned an invalid {name} value")
    return value


def _bytes(value: object, name: str) -> bytes:
    if not isinstance(value, bytes):
        raise RuntimeError(f"Postgres returned an invalid {name} value")
    return value


def _datetime(value: object, name: str) -> datetime:
    if not isinstance(value, datetime):
        raise RuntimeError(f"Postgres returned an invalid {name} value")
    return value


def _optional_datetime(value: object, name: str) -> datetime | None:
    return None if value is None else _datetime(value, name)
