"""Ring token encryption and serialized refresh integration tests."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs
from uuid import UUID, uuid4

import pytest
from psycopg import connect
from pydantic import SecretStr
from services.worker.ring_token_expiry import sweep_expired_ring_tokens
from services.worker.settings import Settings as WorkerSettings

from database_settings import DatabaseSettings
from ring_sandbox import RingVerificationTag, ring_behavior_suite
from support_keys import SureSightTestKeys
from suresight_core.jobs.ids import new_ulid
from suresight_core.ring.crypto import (
    TokenEncryptionError,
    TokenKeyring,
    decrypt_invitation_token,
    decrypt_token,
    encrypt_invitation_token,
    encrypt_token,
)
from suresight_core.ring.settings import RingSettings
from suresight_core.ring.tokens import RingLinkBrokenError, get_ring_token

pytestmark = ring_behavior_suite(RingVerificationTag.ASSUMED)


@dataclass(frozen=True)
class RingFixture:
    """Identifiers and encryption keys for one isolated Ring link."""

    home_id: UUID
    link_id: UUID
    keyring: TokenKeyring


@pytest.fixture
def ring_link(suresight_test_keys: SureSightTestKeys) -> Iterator[RingFixture]:
    """Create one encrypted active Ring link backed by the test Postgres database."""
    dsn = DatabaseSettings.load().database_url
    user_id = uuid4()
    home_id = uuid4()
    link_id, member_id = uuid4(), uuid4()
    keyring = TokenKeyring(
        current_version=1, keys={1: suresight_test_keys.raw("ring-token-encryption")}
    )
    _, refresh_envelope = encrypt_token(keyring, link_id, "refresh", "refresh-original")
    with connect(dsn) as connection:
        connection.execute(
            "INSERT INTO app.users (id, display_name) VALUES (%s, %s)",
            (user_id, "Ring test"),
        )
        connection.execute(
            "INSERT INTO app.homes (id, holder_user_id, name) VALUES (%s, %s, %s)",
            (home_id, user_id, "Ring test home"),
        )
        connection.execute(
            """INSERT INTO app.members (
                   id, home_id, user_id, short_ref, display_name, role, invite_status
               ) VALUES (%s, %s, %s, %s, 'Ring holder', 'holder', 'accepted')""",
            (member_id, home_id, user_id, f"m-{member_id}"),
        )
        connection.execute(
            """
            INSERT INTO app.ring_links (
                id, home_id, ring_account_id, ring_location_id, refresh_token_enc,
                key_version, access_expires_at
            ) VALUES (%s, %s, %s, %s, %s, 1, %s)
            """,
            (
                link_id,
                home_id,
                f"account-{link_id}",
                f"location-{link_id}",
                refresh_envelope,
                datetime.now(UTC) - timedelta(minutes=1),
            ),
        )

    yield RingFixture(home_id=home_id, link_id=link_id, keyring=keyring)

    with connect(dsn) as connection:
        connection.execute("DELETE FROM app.homes WHERE id = %s", (home_id,))
        connection.execute("DELETE FROM app.users WHERE id = %s", (user_id,))


@dataclass
class OAuthServerState:
    """Counts token endpoint calls and captures only non-secret request metadata."""

    calls: int = 0
    grant_types: list[str] = field(default_factory=list[str])
    headers: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])
    invalid_grant: bool = False
    temporarily_failed_refresh_tokens: set[str] = field(default_factory=set[str])
    lock: threading.Lock = field(default_factory=threading.Lock)


@pytest.fixture
def oauth_server() -> Iterator[tuple[str, OAuthServerState]]:
    """Serve a local OAuth endpoint with deterministic successful/error responses."""
    state = OAuthServerState()

    class OAuthHandler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body_size = int(self.headers.get("Content-Length", "0"))
            form = parse_qs(self.rfile.read(body_size).decode("ascii"))
            with state.lock:
                state.calls += 1
                state.grant_types.append(form.get("grant_type", [""])[0])
                state.headers.append(
                    (self.headers.get("User-Agent", ""), self.headers.get("Hardware_Id", ""))
                )
                invalid_grant = state.invalid_grant
                refresh_token = form.get("refresh_token", [""])[0]
                temporary_failure = refresh_token in state.temporarily_failed_refresh_tokens
            time.sleep(0.05)
            if invalid_grant:
                response = json.dumps({"error": "invalid_grant"}).encode("ascii")
                self.send_response(400)
            elif temporary_failure:
                response = json.dumps({"error": "temporarily_unavailable"}).encode("ascii")
                self.send_response(503)
            else:
                response = json.dumps(
                    {
                        "access_token": "access-rotated",
                        "refresh_token": "refresh-rotated",
                        "expires_in": 3600,
                    }
                ).encode("ascii")
                self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

        def log_message(self, format: str, *args: object) -> None:
            """Suppress the standard server log, which may contain request details."""
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), OAuthHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}/token", state
    server.shutdown()
    thread.join()
    server.server_close()


def _settings(
    suresight_test_keys: SureSightTestKeys, endpoint: str, keyring: TokenKeyring
) -> RingSettings:
    """Create valid Ring settings whose token endpoint is the local test server."""
    return RingSettings(
        oauth_client_id=SecretStr("test-client"),
        oauth_client_secret=SecretStr("test-secret"),
        appstore_hmac_key=suresight_test_keys.secret("ring-appstore-hmac"),
        webhook_signing_key=suresight_test_keys.secret("ring-webhook-signing"),
        app_name="SureSight-Test",
        app_version="0.1.0",
        hardware_id=uuid4(),
        token_encryption_keys={1: SecretStr(suresight_test_keys.base64("ring-token-encryption"))},
        current_key_version=keyring.current_version,
        token_endpoint_url=endpoint,
    )


def test_token_encryption_binds_envelope_to_link_and_kind(
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """AES-GCM rejects ciphertext reused for another link or token field."""
    keyring = TokenKeyring(
        current_version=1, keys={1: suresight_test_keys.raw("ring-token-encryption")}
    )
    link_id = uuid4()
    version, envelope = encrypt_token(keyring, link_id, "access", "private-access")

    assert decrypt_token(keyring, link_id, "access", version, envelope) == "private-access"
    with pytest.raises(TokenEncryptionError):
        decrypt_token(keyring, uuid4(), "access", version, envelope)
    with pytest.raises(TokenEncryptionError):
        decrypt_token(keyring, link_id, "refresh", version, envelope)


def test_invitation_token_encryption_binds_envelope_to_invitation(
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """AES-GCM rejects invitation ciphertext reused for another invite."""
    keyring = TokenKeyring(
        current_version=1, keys={1: suresight_test_keys.raw("ring-token-encryption")}
    )
    invitation_id = uuid4()
    version, envelope = encrypt_invitation_token(keyring, invitation_id, "invite-secret")

    assert decrypt_invitation_token(keyring, invitation_id, version, envelope) == "invite-secret"
    with pytest.raises(TokenEncryptionError):
        decrypt_invitation_token(keyring, uuid4(), version, envelope)


def test_concurrent_token_refresh_calls_ring_once(
    suresight_test_keys: SureSightTestKeys,
    ring_link: RingFixture,
    oauth_server: tuple[str, OAuthServerState],
) -> None:
    """Postgres row locking lets concurrent callers share one rotated token."""
    endpoint, state = oauth_server
    dsn = DatabaseSettings.load().database_url
    settings = _settings(suresight_test_keys, endpoint, ring_link.keyring)

    def get_token(_: int) -> str:
        with connect(dsn) as connection:
            return get_ring_token(connection, ring_link.link_id, settings, "ring-test-request")

    with ThreadPoolExecutor(max_workers=8) as executor:
        tokens = list(executor.map(get_token, range(8)))

    assert tokens == ["access-rotated"] * 8
    assert state.calls == 1
    assert state.grant_types == ["refresh_token"]
    assert state.headers[0][0] == "SureSight-Test/0.1.0"
    assert state.headers[0][1] == str(settings.hardware_id)

    with connect(dsn) as connection:
        row = connection.execute(
            """
            SELECT access_token_enc, refresh_token_enc, key_version
            FROM app.ring_links WHERE id = %s
            """,
            (ring_link.link_id,),
        ).fetchone()
    assert row is not None
    assert (
        decrypt_token(ring_link.keyring, ring_link.link_id, "access", row[2], row[0])
        == "access-rotated"
    )
    assert (
        decrypt_token(ring_link.keyring, ring_link.link_id, "refresh", row[2], row[1])
        == "refresh-rotated"
    )


def test_proactive_refresh_rotates_a_still_valid_access_token(
    suresight_test_keys: SureSightTestKeys,
    ring_link: RingFixture,
    oauth_server: tuple[str, OAuthServerState],
) -> None:
    """OpenSpec ring-account-linking: daily refresh rotates tokens before expiry."""
    endpoint, state = oauth_server
    settings = _settings(suresight_test_keys, endpoint, ring_link.keyring)
    now = datetime.now(UTC)
    _, access_envelope = encrypt_token(
        ring_link.keyring, ring_link.link_id, "access", "still-valid"
    )
    with connect(DatabaseSettings.load().database_url) as connection:
        connection.execute(
            """UPDATE app.ring_links SET access_token_enc = %s,
                   access_expires_at = %s, last_refreshed_at = %s WHERE id = %s""",
            (
                access_envelope,
                now + timedelta(hours=1),
                now - timedelta(hours=25),
                ring_link.link_id,
            ),
        )
        refreshed: list[bool] = []
        token = get_ring_token(
            connection,
            ring_link.link_id,
            settings,
            new_ulid(),
            refresh_if_older_than=timedelta(hours=24),
            observe_proactive_refresh=lambda: refreshed.append(True),
        )

    assert token == "access-rotated"
    assert state.calls == 1
    assert refreshed == [True]


def _worker_settings(database_url: str) -> WorkerSettings:
    return WorkerSettings(
        database_url=database_url,
        app_alembic_head="test-head",
        weather_user_agent="SureSight test/0.1 (test@example.invalid)",
    )


def test_proactive_sweep_skips_a_link_refreshed_within_24_hours(
    suresight_test_keys: SureSightTestKeys,
    ring_link: RingFixture,
    oauth_server: tuple[str, OAuthServerState],
) -> None:
    """OpenSpec ring-account-linking: fresh active links are not rotated again."""
    endpoint, state = oauth_server
    settings = _settings(suresight_test_keys, endpoint, ring_link.keyring)
    database_url = DatabaseSettings.load().database_url
    now = datetime.now(UTC)
    _, access_envelope = encrypt_token(ring_link.keyring, ring_link.link_id, "access", "cached")
    with connect(database_url) as connection:
        connection.execute(
            """UPDATE app.ring_links SET access_token_enc = %s,
                   access_expires_at = %s, last_refreshed_at = %s WHERE id = %s""",
            (
                access_envelope,
                now + timedelta(hours=1),
                now - timedelta(hours=23),
                ring_link.link_id,
            ),
        )

    deleted = sweep_expired_ring_tokens(_worker_settings(database_url), now, settings)

    assert deleted == 0
    assert state.calls == 0


def test_proactive_refresh_rechecks_age_after_acquiring_link_lock(
    suresight_test_keys: SureSightTestKeys,
    ring_link: RingFixture,
    oauth_server: tuple[str, OAuthServerState],
) -> None:
    """OpenSpec ring-account-linking: a concurrent refresh avoids duplicate rotation."""
    endpoint, state = oauth_server
    settings = _settings(suresight_test_keys, endpoint, ring_link.keyring)
    database_url = DatabaseSettings.load().database_url
    now = datetime.now(UTC)
    _, access_envelope = encrypt_token(ring_link.keyring, ring_link.link_id, "access", "cached")
    with connect(database_url) as connection:
        connection.execute(
            """UPDATE app.ring_links SET access_token_enc = %s,
                   access_expires_at = %s, last_refreshed_at = %s WHERE id = %s""",
            (
                access_envelope,
                now + timedelta(hours=1),
                now - timedelta(hours=23),
                ring_link.link_id,
            ),
        )
        refreshed: list[bool] = []
        token = get_ring_token(
            connection,
            ring_link.link_id,
            settings,
            new_ulid(),
            refresh_if_older_than=timedelta(hours=24),
            observe_proactive_refresh=lambda: refreshed.append(True),
        )

    assert token == "cached"
    assert state.calls == 0
    assert refreshed == []


def test_proactive_sweep_refreshes_due_link_and_handles_invalid_grant(
    suresight_test_keys: SureSightTestKeys,
    ring_link: RingFixture,
    oauth_server: tuple[str, OAuthServerState],
) -> None:
    """OpenSpec ring-account-linking: due invalid-grant links follow normal unlink handling."""
    endpoint, state = oauth_server
    state.invalid_grant = True
    settings = _settings(suresight_test_keys, endpoint, ring_link.keyring)
    database_url = DatabaseSettings.load().database_url
    now = datetime.now(UTC)
    with connect(database_url) as connection:
        connection.execute(
            "UPDATE app.ring_links SET last_refreshed_at = %s WHERE id = %s",
            (now - timedelta(hours=25), ring_link.link_id),
        )

    refresh_failures: list[bool] = []
    sweep_expired_ring_tokens(
        _worker_settings(database_url),
        now,
        settings,
        observe_refresh_failure=lambda: refresh_failures.append(True),
    )

    assert state.calls == 1
    assert refresh_failures == [True]
    with connect(database_url) as connection:
        row = connection.execute(
            "SELECT status, last_error FROM app.ring_links WHERE id = %s",
            (ring_link.link_id,),
        ).fetchone()
    assert row == ("broken", "invalid_grant")


def test_proactive_sweep_continues_after_one_link_refresh_fails(
    suresight_test_keys: SureSightTestKeys,
    ring_link: RingFixture,
    oauth_server: tuple[str, OAuthServerState],
) -> None:
    """A transient failure for one due link does not block later active links."""
    endpoint, state = oauth_server
    state.temporarily_failed_refresh_tokens.add("refresh-unavailable")
    settings = _settings(suresight_test_keys, endpoint, ring_link.keyring)
    database_url = DatabaseSettings.load().database_url
    now = datetime.now(UTC)
    failed_link_id = ring_link.link_id
    failed_version, failed_refresh = encrypt_token(
        ring_link.keyring, failed_link_id, "refresh", "refresh-unavailable"
    )
    with connect(database_url) as connection:
        connection.execute(
            """UPDATE app.ring_links SET refresh_token_enc = %s,
                   key_version = %s, last_refreshed_at = %s WHERE id = %s""",
            (failed_refresh, failed_version, now - timedelta(hours=25), failed_link_id),
        )
    user_id, home_id, healthy_link_id = _create_active_link(
        database_url,
        ring_link.keyring,
        "refresh-healthy",
        now - timedelta(hours=25),
    )

    try:
        refresh_failures: list[bool] = []
        sweep_expired_ring_tokens(
            _worker_settings(database_url),
            now,
            settings,
            observe_refresh_failure=lambda: refresh_failures.append(True),
        )

        assert state.calls == 2
        assert refresh_failures == [True]
        with connect(database_url) as connection:
            failed = connection.execute(
                "SELECT last_refreshed_at FROM app.ring_links WHERE id = %s",
                (failed_link_id,),
            ).fetchone()
            healthy = connection.execute(
                "SELECT last_refreshed_at FROM app.ring_links WHERE id = %s",
                (healthy_link_id,),
            ).fetchone()
        assert failed == (now - timedelta(hours=25),)
        assert healthy == (now,)
    finally:
        with connect(database_url) as connection:
            connection.execute("DELETE FROM app.homes WHERE id = %s", (home_id,))
            connection.execute("DELETE FROM app.users WHERE id = %s", (user_id,))


def _create_active_link(
    database_url: str,
    keyring: TokenKeyring,
    refresh_token: str,
    last_refreshed_at: datetime,
) -> tuple[UUID, UUID, UUID]:
    """Insert a second independent active Ring link for sweep isolation tests."""
    user_id, home_id, link_id, member_id = (uuid4() for _ in range(4))
    version, refresh_envelope = encrypt_token(keyring, link_id, "refresh", refresh_token)
    with connect(database_url) as connection:
        connection.execute(
            "INSERT INTO app.users (id, display_name) VALUES (%s, %s)",
            (user_id, "Ring sweep test"),
        )
        connection.execute(
            "INSERT INTO app.homes (id, holder_user_id, name) VALUES (%s, %s, %s)",
            (home_id, user_id, "Ring sweep test home"),
        )
        connection.execute(
            """INSERT INTO app.members (
                   id, home_id, user_id, short_ref, display_name, role, invite_status
               ) VALUES (%s, %s, %s, %s, 'Ring sweep test holder', 'holder', 'accepted')""",
            (member_id, home_id, user_id, f"m-{member_id}"),
        )
        connection.execute(
            """INSERT INTO app.ring_links (
                   id, home_id, ring_account_id, ring_location_id, status,
                   refresh_token_enc, key_version, access_expires_at, last_refreshed_at
               ) VALUES (%s, %s, %s, %s, 'active', %s, %s, %s, %s)""",
            (
                link_id,
                home_id,
                f"ring-account-{link_id}",
                f"ring-location-{link_id}",
                refresh_envelope,
                version,
                last_refreshed_at + timedelta(hours=26),
                last_refreshed_at,
            ),
        )
    return user_id, home_id, link_id


def test_invalid_grant_breaks_link_and_enqueues_one_job(
    suresight_test_keys: SureSightTestKeys,
    ring_link: RingFixture,
    oauth_server: tuple[str, OAuthServerState],
) -> None:
    """invalid_grant persists broken state and a single idempotent lapsed job."""
    endpoint, state = oauth_server
    state.invalid_grant = True
    settings = _settings(suresight_test_keys, endpoint, ring_link.keyring)
    dsn = DatabaseSettings.load().database_url
    request_id = new_ulid()

    for _ in range(2):
        with connect(dsn) as connection, pytest.raises(RingLinkBrokenError):
            get_ring_token(connection, ring_link.link_id, settings, request_id)

    assert state.calls == 1
    with connect(dsn) as connection:
        row = connection.execute(
            "SELECT status, last_error FROM app.ring_links WHERE id = %s",
            (ring_link.link_id,),
        ).fetchone()
        jobs = connection.execute(
            """
            SELECT count(*) FROM app.worker_jobs
            WHERE kind = 'ring_link_lapsed' AND idempotency_key = %s
            """,
            (f"ring-link-lapsed:{ring_link.link_id}",),
        ).fetchone()
    assert row == ("broken", "invalid_grant")
    assert jobs == (1,)
