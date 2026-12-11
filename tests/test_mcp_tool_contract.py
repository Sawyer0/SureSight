"""Generated Draft 3.8 role profiles and token-budget contract tests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import tiktoken
from services.mcp.tool_catalog import (
    contract_artifact,
    list_profile_tools,
    profiles,
    tool_contract,
)


def test_tool_profiles_have_fixed_order_and_role_gated_camera_access() -> None:
    """Every profile exposes the stable role list and exact camera gating rule."""
    expected_counts = {
        ("holder", False): 7,
        ("holder", True): 7,
        ("manager", False): 6,
        ("manager", True): 7,
        ("person_at_home", False): 5,
        ("person_at_home", True): 5,
        ("circle_member", False): 5,
        ("circle_member", True): 6,
        ("system_agent", False): 4,
        ("system_agent", True): 4,
    }

    for role, can_look_in in profiles():
        tools = list_profile_tools(role, can_look_in)
        names = [tool.name for tool in tools]
        assert len(names) == expected_counts[(role, can_look_in)]
        assert names == [
            name
            for name in (
                "home_read",
                "media_get",
                "change",
                "message_send",
                "check_in_act",
                "emergency_act",
                "camera_check",
            )
            if name in names
        ]
        assert ("camera_check" in names) == (
            role in {"holder", "person_at_home"}
            or (role in {"manager", "circle_member"} and can_look_in)
        )


def test_draft_38_errata_and_role_change_types_are_serialized() -> None:
    """Schemas keep corrected camera input, reminder wording, and role rules."""
    holder_tools = cast(
        dict[str, Any],
        {tool["name"]: tool for tool in tool_contract("holder", False)},
    )
    camera_device = holder_tools["camera_check"]["inputSchema"]["properties"]["device"]
    assert camera_device == {
        "type": "string",
        "description": "Camera short ref such as cam-1, or all.",
    }
    holder_change = holder_tools["change"]
    assert "Alexa Reminders API" in holder_change["description"]
    assert "routine" in holder_change["description"]

    manager_tools = cast(
        dict[str, Any],
        {tool["name"]: tool for tool in tool_contract("manager", False)},
    )
    change_types = manager_tools["change"]["inputSchema"]["properties"]["changes"]["items"][
        "properties"
    ]["type"]["enum"]
    assert len(change_types) == 16
    assert "set_camera_virtual_sensors" in change_types
    assert "different accepted holder or manager" in manager_tools["change"]["description"]
    assert "set_manager" not in change_types
    assert "set_look_in_access" not in change_types
    assert "set_look_in_pause" not in change_types
    assert "delete_all_data" not in change_types
    assert "invite_family_home" not in change_types

    holder_types = cast(
        dict[str, Any],
        {tool["name"]: tool for tool in tool_contract("holder", False)},
    )["change"]["inputSchema"]["properties"]["changes"]["items"]["properties"]["type"]["enum"]
    assert "invite_family_home" not in holder_types

    holder_messages = holder_tools["message_send"]["inputSchema"]["properties"]["message"]["enum"]
    system_tools = cast(
        dict[str, Any],
        {tool["name"]: tool for tool in tool_contract("system_agent", False)},
    )
    system_messages = system_tools["message_send"]["inputSchema"]["properties"]["message"]["enum"]
    assert "link_ring" in holder_messages and "relink_ring" in holder_messages
    assert "link_ring" not in system_messages and "relink_ring" not in system_messages

    resident_tools = cast(
        dict[str, Any],
        {tool["name"]: tool for tool in tool_contract("person_at_home", False)},
    )
    resident_actions = resident_tools["check_in_act"]["inputSchema"]["properties"]["action"]["enum"]
    assert "consent" in resident_actions and "answer" in resident_actions


def test_checked_in_contract_matches_generator_and_holder_token_budget() -> None:
    """The tracked JSON is generated output and Holder stays within 2,200 tokens."""
    contract_path = Path(__file__).parents[1] / "evals" / "suresight-mcp-tools.json"
    checked_in = json.loads(contract_path.read_text(encoding="utf-8"))
    assert checked_in == contract_artifact()

    holder_tools = tool_contract("holder", False)
    serialized_tools_list = json.dumps(
        {"tools": holder_tools},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    token_count = len(tiktoken.get_encoding("cl100k_base").encode(serialized_tools_list))
    assert token_count <= 2200
