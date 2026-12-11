"""OpenSpec: alexa-smart-home-virtual-sensors worker ChangeReport delivery."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import cast
from uuid import uuid4

import pytest
from psycopg import Connection
from pydantic import SecretStr
from services.worker import job_dispatch
from services.worker.settings import Settings
from services.worker.worker_metrics import WorkerMetrics

from support_keys import SureSightTestKeys
from suresight_core.channels.delivery_types import Channel, NotificationProvider
from suresight_core.domain.errors import SureSightError
from suresight_core.jobs.job_records import WorkerJob
from suresight_core.ring.crypto import TokenKeyring


def _settings(keys: SureSightTestKeys) -> Settings:
    return Settings(
        database_url="postgresql://local/test",
        app_alembic_head="026_alexa_smart_home_sensors",
        weather_user_agent="SureSight/test",
        agent_internal_url="http://agent",
        agent_internal_token=keys.secret("alexa_worker_agent"),
        alexa_lwa_client_id=SecretStr("client-id"),
        alexa_lwa_client_secret=SecretStr("x" * 32),
        alexa_token_keys={1: SecretStr(keys.base64("alexa-token"))},
    )


def test_alexa_change_report_job_uses_sensor_id_and_configured_keyring(
    monkeypatch: pytest.MonkeyPatch,
    suresight_test_keys: SureSightTestKeys,
) -> None:
    sensor_id = uuid4()
    job = WorkerJob(
        id=17,
        home_id=uuid4(),
        kind="alexa_change_report",
        payload={"sensor_id": str(sensor_id)},
        attempts=1,
        max_attempts=3,
        request_id="01ARZ3NDEKTSV4RRFFQ69G5FAV",
        parent_job_id=None,
        pending_children=0,
    )
    captured: dict[str, object] = {}

    def dispatch(
        _connection: object,
        received_sensor_id: object,
        _client: object,
        keyring: TokenKeyring,
        _now: datetime,
    ) -> dict[str, object]:
        captured["sensor_id"] = received_sensor_id
        captured["keyring"] = keyring
        return {"status": "sent"}

    monkeypatch.setattr(job_dispatch, "dispatch_change_report", dispatch)
    result = job_dispatch.process_job(
        cast(Connection[tuple[object, ...]], object()),
        job,
        datetime(2026, 12, 1, tzinfo=UTC),
        _settings(suresight_test_keys),
        cast(dict[Channel, NotificationProvider], {}),
        WorkerMetrics(),
        None,
    )

    assert result == {"status": "sent"}
    assert captured["sensor_id"] == sensor_id
    assert captured["keyring"] == TokenKeyring(
        current_version=1, keys={1: suresight_test_keys.raw("alexa-token")}
    )


def test_alexa_change_report_rejects_missing_sensor_id(
    suresight_test_keys: SureSightTestKeys,
) -> None:
    job = WorkerJob(
        id=18,
        home_id=uuid4(),
        kind="alexa_change_report",
        payload={},
        attempts=1,
        max_attempts=3,
        request_id="01ARZ3NDEKTSV4RRFFQ69G5FAV",
        parent_job_id=None,
        pending_children=0,
    )

    try:
        job_dispatch.process_job(
            cast(Connection[tuple[object, ...]], object()),
            job,
            datetime(2026, 12, 1, tzinfo=UTC),
            _settings(suresight_test_keys),
            cast(dict[Channel, NotificationProvider], {}),
            WorkerMetrics(),
            None,
        )
    except ValueError as error:
        assert str(error) == "Alexa ChangeReport job has no sensor_id"
    else:
        raise AssertionError("A malformed durable job must fail loudly")


def test_package_job_missing_detector_raises_retriable_domain_error(
    suresight_test_keys: SureSightTestKeys,
) -> None:
    class SnapshotExecutor:
        def capture_package_crop(self, _request: object) -> object:
            raise AssertionError("The missing detector is rejected before camera capture")

    job = WorkerJob(
        id=19,
        home_id=uuid4(),
        kind="package_watch",
        payload={"device_id": str(uuid4()), "trigger": "scheduled"},
        attempts=1,
        max_attempts=3,
        request_id="01ARZ3NDEKTSV4RRFFQ69G5FAV",
        parent_job_id=None,
        pending_children=0,
    )
    with pytest.raises(SureSightError) as error:
        job_dispatch._process_package_watch_job(  # pyright: ignore[reportPrivateUsage]
            cast(Connection[tuple[object, ...]], object()),
            job,
            datetime(2026, 12, 1, tzinfo=UTC),
            _settings(suresight_test_keys),
            SnapshotExecutor(),  # type: ignore[arg-type]
            None,
        )
    assert error.value.code == "NOT_CONFIGURED"
