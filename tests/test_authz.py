"""Session-token and real-Postgres authorization boundary tests."""

from __future__ import annotations

import base64
import hashlib
import hmac
from collections.abc import Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol, cast
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastmcp import FastMCP
from psycopg import Connection, connect
from psycopg.errors import CheckViolation
from pydantic import SecretStr, ValidationError
from services.mcp.authentication import SessionAuthMiddleware
from services.mcp.database import ToolDatabasePools
from services.mcp.main import create_app
from services.mcp.settings import Settings

from database_settings import DatabaseSettings
from support_keys import SureSightTestKeys
from suresight_core.authz.membership import verify_membership
from suresight_core.authz.session_tokens import (
    SessionClaims,
    SessionIdentityError,
    SessionTokenError,
    mint_session_token,
    verify_session_token,
)
from suresight_core.jobs.ids import new_ulid

_ISSUER = "suresight-host"
_AUDIENCE = "suresight-mcp"


@dataclass(frozen=True)
class MemberSession:
    """Database identifiers for a test member's signed session."""

    user_id: UUID
    home_id: UUID
    member_id: UUID
    claims: SessionClaims


class JsonHttpResponse(Protocol):
    """Minimal response surface shared by the installed Starlette test client."""

    def json(self) -> object:
        """Decode the HTTP response body as a JSON value."""


@pytest.fixture
def member_session() -> Iterator[MemberSession]:
    """Create one real accepted holder membership and matching token claims."""
    dsn = DatabaseSettings.load().database_url
    user_id = uuid4()
    home_id = uuid4()
    member_id = uuid4()
    with connect(dsn) as connection:
        connection.execute(
            "INSERT INTO app.users (id, display_name) VALUES (%s, %s)",
            (user_id, "Auth holder"),
        )
        connection.execute(
            "INSERT INTO app.homes (id, holder_user_id, name) VALUES (%s, %s, %s)",
            (home_id, user_id, "Auth test home"),
        )
        connection.execute(
            """
            INSERT INTO app.members (
                id, home_id, user_id, short_ref, display_name, role, invite_status,
                can_look_in
            ) VALUES (%s, %s, %s, %s, 'Auth holder', 'holder', 'accepted', TRUE)
            """,
            (
                member_id,
                home_id,
                user_id,
                f"m-{uuid4().hex[:8]}",
            ),
        )
    claims = SessionClaims(
        iss=_ISSUER,
        aud=_AUDIENCE,
        jti=new_ulid(),
        iat=int(datetime.now(UTC).timestamp()),
        exp=int(datetime.now(UTC).timestamp()) + 120,
        user_id=user_id,
        member_id=member_id,
        home_id=home_id,
        role="holder",
        is_person_at_home=False,
        can_look_in=True,
        channel="app",
        thread_id=f"authz-{uuid4()}",
    )
    yield MemberSession(user_id=user_id, home_id=home_id, member_id=member_id, claims=claims)
    with connect(dsn) as connection:
        connection.execute("DELETE FROM app.homes WHERE id = %s", (home_id,))
        connection.execute("DELETE FROM app.users WHERE id = %s", (user_id,))


def _token(claims: SessionClaims, signing_key: bytes) -> str:
    """Sign one test identity token."""
    return mint_session_token(claims, signing_key)


def _expired_token(claims: SessionClaims, signing_key: bytes) -> str:
    """Sign an expired token directly to exercise verifier rejection."""
    now = int(datetime.now(UTC).timestamp())
    expired_claims = claims.model_copy(update={"iat": now - 121, "exp": now - 1})
    header = base64.urlsafe_b64encode(b'{"alg":"HS256","typ":"JWT"}').rstrip(b"=")
    payload = base64.urlsafe_b64encode(expired_claims.model_dump_json().encode("utf-8")).rstrip(
        b"="
    )
    signing_input = header + b"." + payload
    signature = hmac.digest(signing_key, signing_input, hashlib.sha256)
    signature_segment = base64.urlsafe_b64encode(signature).rstrip(b"=")
    return b".".join((header, payload, signature_segment)).decode("ascii")


def _test_client(member_session: MemberSession, signing_key: bytes) -> tuple[TestClient, list[str]]:
    """Build a real Streamable HTTP FastMCP app with one observable test tool."""
    dsn = DatabaseSettings.load().database_url
    database_pools = ToolDatabasePools(dsn, dsn)
    mcp_server = FastMCP(
        "auth-test",
        middleware=[
            SessionAuthMiddleware(
                signing_key,
                _ISSUER,
                _AUDIENCE,
                database_pools,
            )
        ],
    )
    calls: list[str] = []

    @mcp_server.tool(name="home_read")
    def protected_echo(value: str) -> str:
        calls.append(value)
        return value

    @mcp_server.tool(name="message_send")
    def protected_identity(user_id: str) -> str:
        calls.append(user_id)
        return user_id

    mcp_http_app = mcp_server.http_app(
        path="/",
        transport="streamable-http",
        stateless_http=True,
        json_response=True,
    )

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        try:
            async with mcp_http_app.lifespan(application):
                yield
        finally:
            database_pools.close()

    application = FastAPI(lifespan=lifespan)
    application.mount("/", mcp_http_app)
    return TestClient(application), calls


def _rpc_headers(token: str | None, session_id: str | None = None) -> dict[str, str]:
    """Return headers for one Streamable HTTP JSON-RPC request."""
    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    if session_id is not None:
        headers["MCP-Session-Id"] = session_id
        headers["MCP-Protocol-Version"] = "2025-03-26"
    return headers


def _rpc_call(name: str, arguments: dict[str, object]) -> dict[str, object]:
    """Create one JSON-RPC tools/call request."""
    return {
        "jsonrpc": "2.0",
        "id": 2,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    }


def _rpc_list_tools() -> dict[str, object]:
    """Create one JSON-RPC tools/list request."""
    return {"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {}}


def _rpc_initialize() -> dict[str, object]:
    """Create an MCP initialize request for stateful Streamable HTTP."""
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "suresight-test", "version": "0.1.0"},
        },
    }


def _assert_mcp_tool_error(response: JsonHttpResponse) -> None:
    """Require a Streamable HTTP JSON-RPC tool result to be marked as an error."""
    body = response.json()
    if not isinstance(body, dict):
        raise AssertionError("MCP response body must be a JSON object")
    fields = cast(dict[str, object], body)
    result = fields.get("result")
    if not isinstance(result, dict):
        raise AssertionError("MCP tool response must contain a result object")
    result_fields = cast(dict[str, object], result)
    if result_fields.get("isError") is not True:
        raise AssertionError("MCP tool response must have result.isError=true")


def _assert_mcp_rpc_error(response: JsonHttpResponse) -> None:
    """Require a Streamable HTTP JSON-RPC request to return a protocol error."""
    body = response.json()
    if not isinstance(body, dict):
        raise AssertionError("MCP response body must be a JSON object")
    fields = cast(dict[str, object], body)
    if not isinstance(fields.get("error"), dict):
        raise AssertionError("MCP response must contain a JSON-RPC error")


def _assert_mcp_tool_success(response: JsonHttpResponse) -> None:
    """Require a successful Streamable HTTP tool result."""
    body = response.json()
    if not isinstance(body, dict):
        raise AssertionError("MCP response body must be a JSON object")
    fields = cast(dict[str, object], body)
    result = fields.get("result")
    if not isinstance(result, dict):
        raise AssertionError("MCP tool response must contain a result object")
    result_fields = cast(dict[str, object], result)
    if result_fields.get("isError") is not False:
        raise AssertionError("MCP tool response must have result.isError=false")


def test_signed_session_token_checks_signature_issuer_audience_and_expiry(
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """Valid claims round-trip while expiry, audience, signature, and TTL fail closed."""
    signing_key = suresight_test_keys.text("mcp-session-auth").encode("ascii")
    now = int(datetime.now(UTC).timestamp())
    claims = SessionClaims(
        iss=_ISSUER,
        aud=_AUDIENCE,
        jti=new_ulid(),
        iat=now,
        exp=now + 120,
        user_id=uuid4(),
        member_id=uuid4(),
        home_id=uuid4(),
        role="holder",
        is_person_at_home=True,
        can_look_in=False,
        channel="app",
        thread_id="langgraph-thread-01",
    )
    with pytest.raises(ValidationError):
        SessionClaims.model_validate(claims.model_dump(exclude={"is_person_at_home"}))
    system_claims = claims.model_copy(
        update={
            "role": "system_agent",
            "user_id": None,
            "member_id": None,
            "is_person_at_home": True,
        }
    )
    with pytest.raises(SessionTokenError):
        mint_session_token(system_claims, signing_key)
    token = _token(claims, signing_key)
    assert (
        verify_session_token(
            token,
            signing_key,
            issuer=_ISSUER,
            audience=_AUDIENCE,
            now=now,
        )
        == claims
    )
    with pytest.raises(ValidationError):
        SessionClaims(
            iss=_ISSUER,
            aud=_AUDIENCE,
            jti=new_ulid(),
            iat=now,
            exp=now + 120,
            user_id=uuid4(),
            member_id=uuid4(),
            home_id=uuid4(),
            role="holder",
            is_person_at_home=False,
            can_look_in=False,
            channel="app",
            thread_id="t" * 255,
        )
    with pytest.raises(SessionTokenError):
        verify_session_token(token, signing_key, issuer=_ISSUER, audience="other", now=now)
    with pytest.raises(SessionTokenError):
        verify_session_token(token, signing_key, issuer=_ISSUER, audience=_AUDIENCE, now=now + 120)
    altered = f"{token[:-1]}{'A' if token[-1] != 'A' else 'B'}"
    with pytest.raises(SessionTokenError):
        verify_session_token(altered, signing_key, issuer=_ISSUER, audience=_AUDIENCE, now=now)
    long_lived = claims.model_copy(update={"exp": now + 121})
    with pytest.raises(SessionTokenError):
        mint_session_token(long_lived, signing_key)


def test_membership_matches_role_and_rejects_revoked_or_downgraded_member(
    member_session: MemberSession,
) -> None:
    """Holder invariants reject role/revocation changes and stale permission claims."""
    with connect(DatabaseSettings.load().database_url) as connection:
        assert verify_membership(connection, member_session.claims) == member_session.claims

        with pytest.raises(CheckViolation), connection.transaction():
            connection.execute(
                "UPDATE app.members SET role = 'circle_member' WHERE id = %s",
                (member_session.member_id,),
            )
            connection.execute("SET CONSTRAINTS ALL IMMEDIATE")
        with pytest.raises(CheckViolation), connection.transaction():
            connection.execute(
                "UPDATE app.members SET invite_status = 'revoked' WHERE id = %s",
                (member_session.member_id,),
            )
            connection.execute("SET CONSTRAINTS ALL IMMEDIATE")

        connection.execute(
            "UPDATE app.members SET is_person_at_home = TRUE WHERE id = %s",
            (member_session.member_id,),
        )
        with pytest.raises(SessionIdentityError):
            verify_membership(connection, member_session.claims)
        connection.execute(
            "UPDATE app.members SET is_person_at_home = FALSE WHERE id = %s",
            (member_session.member_id,),
        )
        connection.execute(
            "UPDATE app.members SET can_look_in = FALSE WHERE id = %s",
            (member_session.member_id,),
        )
        with pytest.raises(SessionIdentityError):
            verify_membership(connection, member_session.claims)
        updated_claims = member_session.claims.model_copy(update={"can_look_in": False})
        assert verify_membership(connection, updated_claims) == updated_claims


@pytest.mark.parametrize("legacy_role", ["manager", "circle_member"])
def test_membership_rejects_legacy_roles_even_when_database_membership_is_accepted(
    member_session: MemberSession,
    legacy_role: str,
) -> None:
    """Legacy signed V1 role claims are rejected before any DB lookup or dispatch."""
    legacy_claims = member_session.claims.model_copy(update={"role": legacy_role})
    with pytest.raises(SessionIdentityError, match="Only the account holder"):
        verify_membership(cast(Connection[tuple[object, ...]], None), legacy_claims)


def test_membership_preserves_internal_system_agent_sessions() -> None:
    """Internal system-agent sessions do not require a holder membership row."""
    now = int(datetime.now(UTC).timestamp())
    claims = SessionClaims(
        iss=_ISSUER,
        aud=_AUDIENCE,
        jti=new_ulid(),
        iat=now,
        exp=now + 120,
        user_id=None,
        member_id=None,
        home_id=None,
        role="system_agent",
        is_person_at_home=False,
        can_look_in=False,
        channel="system",
    )
    assert verify_membership(cast(Connection[tuple[object, ...]], None), claims) == claims


def test_streamable_http_rejects_missing_and_expired_tokens_before_tool(
    member_session: MemberSession,
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """The actual HTTP transport rejects absent and expired credentials."""
    signing_key = suresight_test_keys.text("mcp-session-auth").encode("ascii")
    client, calls = _test_client(member_session, signing_key)
    request = _rpc_call("home_read", {"value": "must-not-run"})
    with client:
        missing = client.post("/", headers=_rpc_headers(None), json=request)
        assert missing.status_code == 200
        _assert_mcp_tool_error(missing)

        missing_list = client.post("/", headers=_rpc_headers(None), json=_rpc_list_tools())
        assert missing_list.status_code == 200
        _assert_mcp_rpc_error(missing_list)

        expired = client.post(
            "/",
            headers=_rpc_headers(_expired_token(member_session.claims, signing_key)),
            json=request,
        )
        assert expired.status_code == 200
        _assert_mcp_tool_error(expired)
        assert calls == []


def test_streamable_http_rejects_spoofed_identity_arguments(
    member_session: MemberSession,
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """A caller-supplied member id never reaches a registered tool function."""
    signing_key = suresight_test_keys.text("mcp-session-auth").encode("ascii")
    client, calls = _test_client(member_session, signing_key)
    with client:
        response = client.post(
            "/",
            headers=_rpc_headers(_token(member_session.claims, signing_key)),
            json=_rpc_call("message_send", {"user_id": str(uuid4())}),
        )
        assert response.status_code == 200
        _assert_mcp_tool_error(response)
        assert calls == []


def test_streamable_http_rechecks_access_after_tool_call(
    member_session: MemberSession,
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """A changed look-in permission between calls rejects the stale signed session."""
    signing_key = suresight_test_keys.text("mcp-session-auth").encode("ascii")
    client, calls = _test_client(member_session, signing_key)
    with client:
        started = client.post(
            "/",
            headers=_rpc_headers(_token(member_session.claims, signing_key)),
            json=_rpc_call("home_read", {"value": "started"}),
        )
        assert started.status_code == 200
        _assert_mcp_tool_success(started)
        with connect(DatabaseSettings.load().database_url) as connection:
            connection.execute(
                "UPDATE app.members SET can_look_in = FALSE WHERE id = %s",
                (member_session.member_id,),
            )
        response = client.post(
            "/",
            headers=_rpc_headers(_token(member_session.claims, signing_key)),
            json=_rpc_call("home_read", {"value": "resumed"}),
        )
        assert response.status_code == 200
        _assert_mcp_tool_error(response)
        assert calls == ["started"]


def test_mcp_service_mounts_streamable_http_with_configured_lifespan(
    member_session: MemberSession,
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """The MCP service app mounts its Streamable HTTP transport at /mcp."""
    signing_key = suresight_test_keys.text("mcp-session-auth").encode("ascii")
    settings = Settings(
        database_url=DatabaseSettings.load().database_url,
        write_database_url=DatabaseSettings.load().database_url,
        app_alembic_head="041_condition_alert_outbox",
        app_origin="https://app.example.test",
        session_signing_key=SecretStr(suresight_test_keys.text("mcp-session-auth")),
    )
    with TestClient(create_app(settings)) as client:
        initialized = client.post(
            "/mcp/",
            headers=_rpc_headers(_token(member_session.claims, signing_key)),
            json=_rpc_initialize(),
        )
        assert initialized.status_code == 200, initialized.text
        session_id = initialized.headers.get("mcp-session-id")
        assert session_id is not None
        listed = client.post(
            "/mcp/",
            headers=_rpc_headers(_token(member_session.claims, signing_key), session_id),
            json=_rpc_list_tools(),
        )
        assert listed.status_code == 200
        listed_body = cast(dict[str, object], listed.json())
        listed_result = cast(dict[str, object], listed_body["result"])
        listed_tools = cast(list[dict[str, object]], listed_result["tools"])
        assert [tool["name"] for tool in listed_tools] == [
            "home_read",
            "media_get",
            "change",
            "camera_check",
        ]
        response = client.post(
            "/mcp/",
            headers=_rpc_headers(None, session_id),
            json=_rpc_list_tools(),
        )
    assert response.status_code == 401
