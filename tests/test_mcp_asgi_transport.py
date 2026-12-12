"""OpenSpec Stage 4 §2.1 FastMCP ASGI transport scenarios."""

from __future__ import annotations

import base64
import hashlib
import hmac
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any, TypedDict, cast
from uuid import UUID, uuid4

import httpx2
import pytest
from fastmcp.client.transports import StreamableHttpTransport
from langchain.mcp import MCPAdapter
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph  # pyright: ignore[reportMissingTypeStubs]
from langgraph.types import Command, interrupt
from mcp.shared.exceptions import MCPError
from psycopg import Connection, connect
from pydantic import SecretStr
from services.mcp.main import create_app
from services.mcp.settings import Settings

from database_settings import DatabaseSettings
from support_keys import SureSightTestKeys
from suresight_core.authz.session_tokens import SessionClaims, mint_session_token
from suresight_core.jobs.ids import new_ulid
from test_authz import MemberSession


@pytest.fixture
def asgi_member_session() -> Iterator[MemberSession]:
    dsn = DatabaseSettings.load().database_url
    user_id, holder_user_id = uuid4(), uuid4()
    home_id, member_id, holder_member_id = uuid4(), uuid4(), uuid4()
    with connect(dsn) as connection:
        connection.execute(
            "INSERT INTO app.users (id, display_name) VALUES (%s, 'ASGI MCP manager'), "
            "(%s, 'ASGI MCP holder')",
            (user_id, holder_user_id),
        )
        connection.execute(
            "INSERT INTO app.homes (id, holder_user_id, name) "
            "VALUES (%s, %s, 'ASGI MCP test home')",
            (home_id, holder_user_id),
        )
        connection.execute(
            """INSERT INTO app.members (
                   id, home_id, user_id, short_ref, display_name, role, invite_status,
                   can_look_in
               ) VALUES (%s, %s, %s, %s, 'ASGI MCP holder', 'holder', 'accepted', FALSE),
                        (%s, %s, %s, %s, 'ASGI MCP manager', 'manager', 'accepted', TRUE)""",
            (
                holder_member_id,
                home_id,
                holder_user_id,
                f"h-{uuid4().hex[:8]}",
                member_id,
                home_id,
                user_id,
                f"m-{uuid4().hex[:8]}",
            ),
        )
    now = int(datetime.now(UTC).timestamp())
    claims = SessionClaims(
        iss="suresight-host",
        aud="suresight-mcp",
        jti=new_ulid(),
        iat=now,
        exp=now + 120,
        user_id=user_id,
        member_id=member_id,
        home_id=home_id,
        role="manager",
        is_person_at_home=False,
        can_look_in=True,
        channel="app",
        thread_id=f"asgi-{new_ulid()}",
    )
    yield MemberSession(user_id, home_id, member_id, claims)
    with connect(dsn) as connection:
        connection.execute("DELETE FROM app.homes WHERE id = %s", (home_id,))
        connection.execute("DELETE FROM app.users WHERE id IN (%s, %s)", (user_id, holder_user_id))


def _expired_token(claims: SessionClaims, signing_key: bytes) -> str:
    now = int(datetime.now(UTC).timestamp())
    expired_claims = claims.model_copy(update={"iat": now - 121, "exp": now - 1})
    header = base64.urlsafe_b64encode(b'{"alg":"HS256","typ":"JWT"}').rstrip(b"=")
    payload = base64.urlsafe_b64encode(expired_claims.model_dump_json().encode("utf-8")).rstrip(
        b"="
    )
    signing_input = header + b"." + payload
    signature = hmac.digest(signing_key, signing_input, hashlib.sha256)
    return b".".join((header, payload, base64.urlsafe_b64encode(signature).rstrip(b"="))).decode(
        "ascii"
    )


class _ResumeState(TypedDict):
    result: str


def _service_settings(signing_key: str, keys: SureSightTestKeys) -> Settings:
    dsn = DatabaseSettings.load().database_url
    return Settings(
        database_url=dsn,
        write_database_url=dsn,
        app_alembic_head="030_membership_audit_context",
        app_origin="https://app.example.test",
        session_signing_key=SecretStr(signing_key),
        invitation_token_encryption_keys={1: SecretStr(keys.base64("mcp-asgi-token-key"))},
        invitation_current_key_version=1,
        app_env="test",
    )


def _transport(
    app: Any,
    token: str | None,
    response_statuses: list[int] | None = None,
) -> StreamableHttpTransport:
    headers = {} if token is None else {"Authorization": f"Bearer {token}"}

    def client_factory(
        headers: dict[str, str] | None = None,
        timeout: httpx2.Timeout | None = None,
        auth: httpx2.Auth | None = None,
        **options: Any,
    ) -> httpx2.AsyncClient:
        event_hooks: dict[str, list[Any]] = {}
        statuses = response_statuses
        if statuses is not None:

            async def record_response(response: httpx2.Response) -> None:
                statuses.append(response.status_code)

            event_hooks["response"] = [record_response]
        return httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="http://mcp.test",
            headers=headers,
            timeout=timeout,
            auth=auth,
            event_hooks=event_hooks,
            **options,
        )

    return StreamableHttpTransport(
        "http://mcp.test/mcp/",
        headers=headers,
        httpx_client_factory=client_factory,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("credential_state", ["missing", "expired"])
async def test_mcp_adapter_asgi_transport_rejects_missing_or_expired_bearer_auth(
    credential_state: str,
    asgi_member_session: MemberSession,
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """Requirement: Fast PR gate rejects missing or expired auth through ASGI MCPAdapter."""
    signing_key = suresight_test_keys.text("mcp-session-auth")
    app = create_app(_service_settings(signing_key, suresight_test_keys))
    token = (
        None
        if credential_state == "missing"
        else _expired_token(asgi_member_session.claims, signing_key.encode("ascii"))
    )
    response_statuses: list[int] = []

    async with app.router.lifespan_context(app):
        try:
            async with MCPAdapter(_transport(app, token, response_statuses)) as adapter:
                await adapter.list_tools(cache_mode="bypass")
        except (MCPError, BaseExceptionGroup) as error:
            assert _contains_exception(error, MCPError)
        else:
            pytest.fail("MCPAdapter unexpectedly accepted missing or expired auth")

    assert 401 in response_statuses


@pytest.mark.asyncio
async def test_mcp_adapter_asgi_transport_calls_home_read_against_postgres(
    asgi_member_session: MemberSession,
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """Requirement: Fast PR gate executes MCPAdapter tools/call through ASGI against Postgres."""
    signing_key = suresight_test_keys.text("mcp-session-auth")
    app = create_app(_service_settings(signing_key, suresight_test_keys))
    token = mint_session_token(asgi_member_session.claims, signing_key.encode("ascii"))

    async with app.router.lifespan_context(app), MCPAdapter(_transport(app, token)) as adapter:
        tools = await adapter.list_tools(cache_mode="bypass")
        home_read = next(tool for tool in tools if tool.name == "home_read")
        output = await home_read.ainvoke(
            {"home_id": str(asgi_member_session.home_id), "view": "settings"}
        )

    assert "check-in" in _tool_text(output)


@pytest.mark.asyncio
async def test_mcp_adapter_command_resume_rechecks_downgraded_role_through_asgi(
    asgi_member_session: MemberSession,
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """Requirement: Fast PR gate rejects a resumed change after membership downgrade."""
    signing_key = suresight_test_keys.text("mcp-session-auth")
    app = create_app(_service_settings(signing_key, suresight_test_keys))
    token = mint_session_token(asgi_member_session.claims, signing_key.encode("ascii"))
    dsn = DatabaseSettings.load().database_url
    config: RunnableConfig = {"configurable": {"thread_id": asgi_member_session.claims.thread_id}}

    async with app.router.lifespan_context(app), MCPAdapter(_transport(app, token)) as adapter:
        tools = await adapter.list_tools(cache_mode="bypass")
        change = next(tool for tool in tools if tool.name == "change")
        graph_builder: Any = StateGraph(_ResumeState)

        async def propose_change(_state: _ResumeState) -> _ResumeState:
            interrupt({"purpose": "verify session again after resume"})
            value = await change.ainvoke(
                {
                    "home_id": str(asgi_member_session.home_id),
                    "changes": [{"type": "set_away", "params": {"until": None}}],
                }
            )
            return {"result": str(value)}

        graph_builder.add_node("propose", propose_change)
        graph_builder.add_edge(START, "propose")
        graph_builder.add_edge("propose", END)
        graph = graph_builder.compile(checkpointer=InMemorySaver())
        suspended = await graph.ainvoke({"result": ""}, config)
        assert "__interrupt__" in suspended
        with connect(dsn) as connection:
            confirmations_before = _pending_confirmation_count(
                connection, asgi_member_session.home_id
            )
            connection.execute(
                "UPDATE app.members SET role = 'circle_member' WHERE id = %s",
                (asgi_member_session.member_id,),
            )

        try:
            resumed = await graph.ainvoke(Command(resume={"action": "accept"}), config)
            assert "An internal error occurred" in _tool_text(resumed["result"])
            with connect(dsn) as connection:
                confirmations_after = _pending_confirmation_count(
                    connection, asgi_member_session.home_id
                )
        finally:
            with connect(dsn) as connection:
                connection.execute(
                    "UPDATE app.members SET role = 'manager' WHERE id = %s",
                    (asgi_member_session.member_id,),
                )
        assert confirmations_after == confirmations_before


def _tool_text(value: object) -> str:
    """Extract the text returned by MCPAdapter's content-block result contract."""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        texts: list[str] = []
        for item in cast(list[object], value):
            if isinstance(item, dict):
                text_value = cast(dict[str, object], item).get("text")
                if isinstance(text_value, str):
                    texts.append(text_value)
        return "\n".join(texts)
    return ""


def _contains_exception(error: BaseException, expected: type[BaseException]) -> bool:
    """Find an expected protocol error inside FastMCP's exception groups."""
    if isinstance(error, expected):
        return True
    if isinstance(error, BaseExceptionGroup):
        group = cast(BaseExceptionGroup[BaseException], error)
        return any(_contains_exception(nested, expected) for nested in group.exceptions)
    return False


def _pending_confirmation_count(connection: Connection[Any], home_id: UUID) -> int:
    """Count home confirmations while validating the role downgrade side effect."""
    row = connection.execute(
        "SELECT count(*) FROM app.pending_confirmations WHERE home_id = %s",
        (home_id,),
    ).fetchone()
    if row is None or not isinstance(row[0], int):
        raise RuntimeError("Postgres returned an invalid confirmation count")
    return row[0]
