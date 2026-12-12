"""Tests for MCP approval routing around validated change requests."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import cast
from uuid import UUID, uuid4

import pytest
from fastmcp import FastMCP
from fastmcp.tools import InputRequiredToolResult
from fastmcp.tools.base import ToolResult
from psycopg import connect
from psycopg_pool import ConnectionPool
from services.mcp.change_confirmation_flow import (
    active_person_at_home_ids,
    find_pending_confirmation,
    pending_change_result,
    verified_thread_id,
)
from services.mcp.change_tool import create_change_tool

from database_settings import DatabaseSettings
from support_keys import SureSightTestKeys
from suresight_core.authz.session_tokens import SessionClaims
from suresight_core.changes.confirmations import create_pending_confirmation
from suresight_core.changes.contracts import validate_change_batch
from suresight_core.db.pools import create_write_pool
from suresight_core.jobs.ids import new_ulid
from suresight_core.ring.crypto import TokenKeyring


class _Rows:
    def __init__(self, rows: Sequence[tuple[object, ...]]) -> None:
        self._rows = list(rows)

    def fetchall(self) -> list[tuple[object, ...]]:
        return self._rows

    def fetchone(self) -> tuple[object, ...] | None:
        return self._rows[0] if self._rows else None


class _Connection:
    def __init__(self, rows: Sequence[tuple[object, ...]]) -> None:
        self.rows = rows
        self.query = ""
        self.parameters: tuple[object, ...] = ()

    def execute(self, query: str, parameters: tuple[object, ...]) -> _Rows:
        self.query = query
        self.parameters = parameters
        return _Rows(self.rows)


class _StateContext:
    def __init__(self, state: dict[str, object]) -> None:
        self.state = state

    async def get_state(self, key: str) -> object:
        return self.state.get(key)


def _claims(thread_id: str | None = None) -> SessionClaims:
    return SessionClaims(
        iss="suresight-host",
        aud="suresight-mcp",
        jti=new_ulid(),
        iat=1,
        exp=2,
        user_id=uuid4(),
        member_id=uuid4(),
        home_id=uuid4(),
        role="holder",
        is_person_at_home=False,
        can_look_in=False,
        channel="app",
        thread_id=thread_id,
    )


def test_change_tool_registers_public_name_and_contract_arguments(
    suresight_test_keys: SureSightTestKeys,
) -> None:
    server = FastMCP("SureSight test")
    server.tool(name="change")(
        create_change_tool(
            "https://app.example.test",
            TokenKeyring(
                current_version=1, keys={1: suresight_test_keys.raw("mcp-change-tool-token")}
            ),
        )
    )
    registered = asyncio.run(server.get_tool("change"))

    assert registered is not None
    assert registered.name == "change"
    assert set(registered.parameters["properties"]) == {"home_id", "changes"}


def test_person_at_home_lookup_is_home_scoped_and_deterministic() -> None:
    home_id = uuid4()
    first_member_id, second_member_id = uuid4(), uuid4()
    connection = _Connection([(first_member_id,), (second_member_id,)])

    result = active_person_at_home_ids(connection, home_id)  # type: ignore[arg-type]

    assert result == (first_member_id, second_member_id)
    assert "is_person_at_home IS TRUE" in connection.query
    assert "invite_status = 'accepted'" in connection.query
    assert "ORDER BY id" in connection.query
    assert connection.parameters == (home_id,)


def test_pending_confirmation_unpacks_all_selected_columns() -> None:
    now = datetime.now(UTC)
    claims = _claims(thread_id="thread-1")
    confirmation_id, approver_id = uuid4(), uuid4()
    connection = _Connection(
        [
            (
                confirmation_id,
                "pending",
                [approver_id],
                "elicitation-1",
                now.replace(year=now.year + 1),
                claims.home_id,
                claims.member_id,
                "thread-1",
            )
        ]
    )

    result = find_pending_confirmation(
        connection,  # type: ignore[arg-type]
        claims,
        "batch-hash",
        now,
    )

    assert result == (confirmation_id, "pending", (approver_id,), "elicitation-1")
    assert "langgraph_thread_id" in connection.query


def test_caller_only_app_change_returns_url_mode() -> None:
    confirmation_id = uuid4()

    result = pending_change_result(
        confirmation_id,
        new_ulid(),
        (uuid4(),),
        caller_only=True,
        channel="app",
        app_origin="https://app.example.test",
    )

    assert isinstance(result, InputRequiredToolResult)
    assert str(confirmation_id) in str(result.model_dump(mode="json"))


def test_multi_party_change_returns_waiting_on_approvers() -> None:
    confirmation_id = uuid4()
    caller_id, person_at_home_id = uuid4(), uuid4()

    result = pending_change_result(
        confirmation_id,
        new_ulid(),
        (caller_id, person_at_home_id),
        caller_only=False,
        channel="app",
        app_origin="https://app.example.test",
    )

    assert result == {
        "status": "WAITING_ON",
        "confirmation_id": str(confirmation_id),
        "required_approver_ids": [str(caller_id), str(person_at_home_id)],
    }


def test_signed_claim_supplies_thread_id() -> None:
    thread_id = "conversation-thread"

    assert verified_thread_id(_claims(thread_id)) == thread_id
    assert verified_thread_id(_claims()) is None


@pytest.mark.parametrize("terminal_status", ("applied", "declined"))
def test_terminal_batch_can_be_proposed_again(
    terminal_status: str,
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """A terminal row with the same hash does not suppress a later proposal."""
    dsn = DatabaseSettings.load().database_url
    user_id, home_id, member_id = uuid4(), uuid4(), uuid4()
    now = datetime.now(UTC)
    thread_id = f"thread-{new_ulid()}"
    claims = SessionClaims(
        iss="suresight-host",
        aud="suresight-mcp",
        jti=new_ulid(),
        iat=int(now.timestamp()),
        exp=int(now.timestamp()) + 120,
        user_id=user_id,
        member_id=member_id,
        home_id=home_id,
        role="holder",
        is_person_at_home=False,
        can_look_in=False,
        channel="app",
        thread_id=thread_id,
    )
    changes: list[dict[str, object]] = [{"type": "set_look_in_pause", "params": {"paused": True}}]
    validated = validate_change_batch("holder", changes)
    pool: ConnectionPool = create_write_pool(dsn)
    try:
        with connect(dsn) as connection:
            connection.execute(
                "INSERT INTO app.users (id, display_name) VALUES (%s, 'Repeat proposer')",
                (user_id,),
            )
            connection.execute(
                "INSERT INTO app.homes (id, holder_user_id, name) "
                "VALUES (%s, %s, 'Repeat proposal')",
                (home_id, user_id),
            )
            connection.execute(
                """
                INSERT INTO app.members (
                    id, home_id, user_id, short_ref, display_name, role, invite_status
                ) VALUES (%s, %s, %s, 'holder-repeat', 'Holder', 'holder', 'accepted')
                """,
                (member_id, home_id, user_id),
            )
            old_confirmation, _ = create_pending_confirmation(
                connection,
                claims=claims,
                changes=validated,
                approval_mode="caller_only",
                channel="app",
                required_approver_ids=(member_id,),
                now=now,
                langgraph_thread_id=thread_id,
            )
            connection.execute(
                "UPDATE app.pending_confirmations SET status = %s WHERE id = %s",
                (terminal_status, old_confirmation.id),
            )

        state_context = _StateContext(
            {"suresight_session_claims": claims, "suresight_database_pool": pool}
        )
        result = asyncio.run(
            create_change_tool(
                "https://app.example.test",
                TokenKeyring(
                    current_version=1, keys={1: suresight_test_keys.raw("mcp-change-tool-token")}
                ),
            )(
                str(home_id),
                changes,
                state_context,  # type: ignore[arg-type]
            )
        )

        assert isinstance(result, InputRequiredToolResult)
        with connect(dsn) as connection:
            rows = connection.execute(
                """
                SELECT id, status FROM app.pending_confirmations
                WHERE home_id = %s AND actor_member_id = %s ORDER BY created_at, id
                """,
                (home_id, member_id),
            ).fetchall()
        assert len(rows) == 2
        assert rows[0] == (old_confirmation.id, terminal_status)
        assert rows[1][0] != old_confirmation.id
        assert rows[1][1] == "pending"
    finally:
        pool.close()
        with connect(dsn) as connection:
            connection.execute("DELETE FROM app.homes WHERE id = %s", (home_id,))
            connection.execute("DELETE FROM app.users WHERE id = %s", (user_id,))


@pytest.mark.parametrize(
    ("resume_status", "expected_error"),
    (("approved", None), ("declined", "DECLINED")),
)
def test_caller_only_resume_routes_exact_confirmation(
    resume_status: str,
    expected_error: str | None,
    suresight_test_keys: SureSightTestKeys,
) -> None:
    """The real change tool applies approval or surfaces decline for the signed row."""
    dsn = DatabaseSettings.load().database_url
    user_id, home_id, member_id = uuid4(), uuid4(), uuid4()
    now = datetime.now(UTC)
    thread_id = f"thread-{new_ulid()}"
    claims = SessionClaims(
        iss="suresight-host",
        aud="suresight-mcp",
        jti=new_ulid(),
        iat=int(now.timestamp()),
        exp=int(now.timestamp()) + 120,
        user_id=user_id,
        member_id=member_id,
        home_id=home_id,
        role="holder",
        is_person_at_home=False,
        can_look_in=False,
        channel="app",
        thread_id=thread_id,
    )
    changes: list[dict[str, object]] = [{"type": "set_look_in_pause", "params": {"paused": True}}]
    pool: ConnectionPool = create_write_pool(dsn)
    keyring = TokenKeyring(
        current_version=1, keys={1: suresight_test_keys.raw("mcp-change-tool-token")}
    )
    tool = create_change_tool("https://app.example.test", keyring)
    try:
        with connect(dsn) as connection:
            connection.execute(
                "INSERT INTO app.users (id, display_name) VALUES (%s, 'Resume proposer')",
                (user_id,),
            )
            connection.execute(
                "INSERT INTO app.homes (id, holder_user_id, name) "
                "VALUES (%s, %s, 'Resume proposal')",
                (home_id, user_id),
            )
            connection.execute(
                """
                INSERT INTO app.members (
                    id, home_id, user_id, short_ref, display_name, role, invite_status
                ) VALUES (%s, %s, %s, 'holder-resume', 'Holder', 'holder', 'accepted')
                """,
                (member_id, home_id, user_id),
            )
        state_context = _StateContext(
            {"suresight_session_claims": claims, "suresight_database_pool": pool}
        )
        pending_result = asyncio.run(tool(str(home_id), changes, state_context))  # type: ignore[arg-type]
        assert isinstance(pending_result, InputRequiredToolResult)
        with connect(dsn) as connection:
            confirmation_row = connection.execute(
                """
                SELECT id FROM app.pending_confirmations
                WHERE home_id = %s AND actor_member_id = %s AND langgraph_thread_id = %s
                """,
                (home_id, member_id, thread_id),
            ).fetchone()
            assert confirmation_row is not None
            confirmation_id = confirmation_row[0]
            assert isinstance(confirmation_id, UUID)
            connection.execute(
                "UPDATE app.pending_confirmations SET status = %s WHERE id = %s",
                (resume_status, confirmation_id),
            )

        resumed_context = _StateContext(
            {
                "suresight_session_claims": claims.model_copy(
                    update={"confirmation_id": confirmation_id}
                ),
                "suresight_database_pool": pool,
            }
        )
        resumed_result = asyncio.run(tool(str(home_id), changes, resumed_context))  # type: ignore[arg-type]
        with connect(dsn) as connection:
            final_state = connection.execute(
                """
                SELECT pc.status, h.look_in_paused
                FROM app.pending_confirmations pc JOIN app.homes h ON h.id = pc.home_id
                WHERE pc.id = %s
                """,
                (confirmation_id,),
            ).fetchone()
            assert final_state is not None
            stored_status, paused = final_state
            audit_row = connection.execute(
                "SELECT count(*) FROM app.change_log WHERE confirmation_id = %s",
                (confirmation_id,),
            ).fetchone()
            assert audit_row is not None
            audit_count = audit_row[0]
            confirmation_row_count = connection.execute(
                "SELECT count(*) FROM app.pending_confirmations "
                "WHERE home_id = %s AND actor_member_id = %s",
                (home_id, member_id),
            ).fetchone()
            assert confirmation_row_count is not None
            confirmation_count = confirmation_row_count[0]

        if expected_error is None:
            assert isinstance(resumed_result, dict)
            assert resumed_result["status"] == "APPLIED"
            assert resumed_result["confirmation_id"] == str(confirmation_id)
            change_refs = cast(list[object], resumed_result["change_refs"])
            assert isinstance(change_refs, list) and len(change_refs) == 1
            assert isinstance(change_refs[0], str)
            assert stored_status == "applied"
            assert paused is True
            assert audit_count == 1
        else:
            assert isinstance(resumed_result, ToolResult)
            assert resumed_result.is_error
            assert expected_error in str(resumed_result.content)
            assert stored_status == "declined"
            assert paused is False
            assert audit_count == 0
            assert confirmation_count == 1
    finally:
        pool.close()
        with connect(dsn) as connection:
            connection.execute("DELETE FROM app.homes WHERE id = %s", (home_id,))
            connection.execute("DELETE FROM app.users WHERE id = %s", (user_id,))
