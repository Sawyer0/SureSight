"""Tests for MCP approval routing around validated change requests."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from uuid import uuid4

from fastmcp import FastMCP
from fastmcp.tools import InputRequiredToolResult
from services.mcp.change_tool import (
    active_person_at_home_ids,
    create_change_tool,
    pending_change_result,
    verified_thread_id,
)

from suresight_core.authz.session_tokens import SessionClaims
from suresight_core.jobs.ids import new_ulid
from suresight_core.ring.crypto import TokenKeyring


class _Rows:
    def __init__(self, rows: Sequence[tuple[object, ...]]) -> None:
        self._rows = list(rows)

    def fetchall(self) -> list[tuple[object, ...]]:
        return self._rows


class _Connection:
    def __init__(self, rows: Sequence[tuple[object, ...]]) -> None:
        self.rows = rows
        self.query = ""
        self.parameters: tuple[object, ...] = ()

    def execute(self, query: str, parameters: tuple[object, ...]) -> _Rows:
        self.query = query
        self.parameters = parameters
        return _Rows(self.rows)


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
        can_look_in=False,
        channel="app",
        thread_id=thread_id,
    )


def test_change_tool_registers_public_name_and_contract_arguments() -> None:
    server = FastMCP("SureSight test")
    server.tool(name="change")(
        create_change_tool(
            "https://app.example.test",
            TokenKeyring(current_version=1, keys={1: b"k" * 32}),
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
    assert "role = 'person_at_home'" in connection.query
    assert "invite_status = 'accepted'" in connection.query
    assert "ORDER BY id" in connection.query
    assert connection.parameters == (home_id,)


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
