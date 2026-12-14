"""OpenSpec camera-state-routine-triggers: package status is visible after 24 hours."""

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import UUID

from psycopg import Connection
from services.api.routes.home_status import package_waiting_summary

HOME_ID = UUID("11111111-1111-4111-8111-111111111111")
NOW = datetime(2026, 12, 11, 12, tzinfo=UTC)


class _Result:
    def __init__(
        self,
        row: tuple[object, ...] | None = None,
        rows: Sequence[tuple[object, ...]] | None = None,
    ):
        self._row = row
        self._rows = list(rows or [])

    def fetchone(self) -> tuple[object, ...] | None:
        return self._row

    def fetchall(self) -> list[tuple[object, ...]]:
        return self._rows


class _Connection:
    def __init__(
        self,
        *,
        consent: bool,
        devices: Sequence[tuple[object, ...]],
    ):
        self.consent = consent
        self.devices = devices

    def execute(self, query: str, _params: object) -> _Result:
        if "FROM app.home_consents" in query:
            return _Result((self.consent,))
        if "FROM app.devices" in query:
            return _Result(rows=self.devices)
        raise AssertionError("Unexpected package status query")


def test_package_status_reports_waiting_and_clear_states() -> None:
    recent = NOW - timedelta(minutes=10)
    configured = [(recent, recent, "PACKAGE_PRESENT", True)]
    assert package_waiting_summary(
        cast(
            Connection[tuple[object, ...]],
            _Connection(consent=True, devices=configured),
        ),
        HOME_ID,
        NOW,
    ) == {"enabled": True, "status": "waiting"}
    assert package_waiting_summary(
        cast(
            Connection[tuple[object, ...]],
            _Connection(consent=True, devices=[(recent, recent, "NO_PACKAGE", False)]),
        ),
        HOME_ID,
        NOW,
    ) == {"enabled": True, "status": "clear"}


def test_package_status_reports_cannot_confirm_after_24_hours() -> None:
    enabled_at = NOW - timedelta(hours=24)
    summary = package_waiting_summary(
        cast(
            Connection[tuple[object, ...]],
            _Connection(
                consent=True,
                devices=[(None, enabled_at, None, False)],
            ),
        ),
        HOME_ID,
        NOW,
    )
    assert summary == {"enabled": True, "status": "cant_confirm"}


def test_package_status_reports_checking_before_first_camera_look() -> None:
    summary = package_waiting_summary(
        cast(
            Connection[tuple[object, ...]],
            _Connection(consent=True, devices=[(None, NOW, None, False)]),
        ),
        HOME_ID,
        NOW,
    )
    assert summary == {"enabled": True, "status": "checking"}


def test_package_status_stays_checking_after_baseline_only_look() -> None:
    summary = package_waiting_summary(
        cast(
            Connection[tuple[object, ...]],
            _Connection(consent=True, devices=[(None, NOW, "BASELINE", False)]),
        ),
        HOME_ID,
        NOW,
    )
    assert summary == {"enabled": True, "status": "checking"}


def test_package_status_hides_sensor_state_when_consent_is_withdrawn() -> None:
    summary = package_waiting_summary(
        cast(
            Connection[tuple[object, ...]],
            _Connection(
                consent=False,
                devices=[(NOW, NOW, "PACKAGE_PRESENT", True)],
            ),
        ),
        HOME_ID,
        NOW,
    )
    assert summary == {"enabled": True, "status": "consent_required"}


def test_package_status_works_without_alexa_sensor_state() -> None:
    recent = NOW - timedelta(minutes=10)
    summary = package_waiting_summary(
        cast(
            Connection[tuple[object, ...]],
            _Connection(
                consent=True,
                devices=[(recent, recent, "PACKAGE_PRESENT", True)],
            ),
        ),
        HOME_ID,
        NOW,
    )
    assert summary == {"enabled": True, "status": "waiting"}
