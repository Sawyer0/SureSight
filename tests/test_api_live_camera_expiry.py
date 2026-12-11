"""API expiry-loop behavior for durable Ring WHEP cleanup."""

from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID, uuid4

import httpx
import pytest
from services.api import live_camera_expiry
from services.api.settings import Settings

from ring_sandbox import RingVerificationTag, ring_behavior_suite
from suresight_core.db.live_camera_sessions import DueLiveCameraSession
from suresight_core.ring.settings import RingSettings

pytestmark = ring_behavior_suite(RingVerificationTag.ASSUMED)


async def run_inline[**P, R](func: Callable[P, R], *args: P.args, **kwargs: P.kwargs) -> R:
    """Run synchronous database fakes inline so tests need no worker threads."""
    return func(*args, **kwargs)


@pytest.mark.asyncio
async def test_expiry_loop_deletes_due_location_and_marks_session_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Delete the exact Ring WHEP Location and mark its durable session closed."""
    session = DueLiveCameraSession(
        uuid4(), uuid4(), "https://api.amazonvision.com/session?id=opaque-location"
    )
    now = datetime.now(UTC)
    closed: list[tuple[object, ...]] = []

    def load_due(_: str, __: datetime) -> tuple[DueLiveCameraSession, ...]:
        return (session,)

    def access_token(_: str, __: RingSettings, ___: UUID) -> str:
        return "hidden-test-token"

    def mark_closed(_: str, session_id: UUID, opened_at: datetime) -> bool:
        closed.append((session_id, opened_at))
        return True

    monkeypatch.setattr(live_camera_expiry, "_load_due_sessions", load_due)
    monkeypatch.setattr(live_camera_expiry, "_access_token", access_token)
    monkeypatch.setattr(live_camera_expiry, "_mark_closed", mark_closed)
    monkeypatch.setattr(live_camera_expiry, "run_in_threadpool", run_inline)

    def ring_delete(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == session.ring_location_url
        assert request.headers["authorization"] == "Bearer hidden-test-token"
        assert request.headers["user-agent"] == "SureSight/test"
        assert request.headers["hardware_id"] == "00000000-0000-4000-8000-000000000001"
        return httpx.Response(204)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(ring_delete), follow_redirects=False
    ) as client:
        count = await live_camera_expiry.close_overdue_live_sessions(
            Settings(database_url="postgresql://localhost/test", app_alembic_head="head"),
            RingSettings.model_construct(
                app_name="SureSight",
                app_version="test",
                hardware_id=UUID("00000000-0000-4000-8000-000000000001"),
            ),
            client,
            now,
        )

    assert count == 1
    assert len(closed) == 1


@pytest.mark.asyncio
async def test_expiry_loop_persists_retry_without_logging_location(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Persist a retry for failed Ring cleanup without logging the session URL."""
    location = "https://api.amazonvision.com/session?id=private-location"
    session = DueLiveCameraSession(uuid4(), uuid4(), location)
    retries: list[tuple[object, ...]] = []

    def load_due(_: str, __: datetime) -> tuple[DueLiveCameraSession, ...]:
        return (session,)

    def access_token(_: str, __: RingSettings, ___: UUID) -> str:
        return "hidden-test-token"

    def record_failure(_: str, session_id: UUID, attempted_at: datetime) -> bool:
        retries.append((session_id, attempted_at))
        return True

    monkeypatch.setattr(live_camera_expiry, "_load_due_sessions", load_due)
    monkeypatch.setattr(live_camera_expiry, "_access_token", access_token)
    monkeypatch.setattr(live_camera_expiry, "_record_close_failure", record_failure)
    monkeypatch.setattr(live_camera_expiry, "run_in_threadpool", run_inline)

    def ring_delete(_: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(ring_delete), follow_redirects=False
    ) as client:
        count = await live_camera_expiry.close_overdue_live_sessions(
            Settings(database_url="postgresql://localhost/test", app_alembic_head="head"),
            RingSettings.model_construct(
                app_name="SureSight",
                app_version="test",
                hardware_id=UUID("00000000-0000-4000-8000-000000000001"),
            ),
            client,
            datetime.now(UTC),
        )

    assert count == 0
    assert len(retries) == 1
    assert location not in caplog.text
