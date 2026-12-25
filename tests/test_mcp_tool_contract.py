"""MCP contract tests for the single-holder-home-account OpenSpec requirement."""

# openspec/changes/pivot-ring-alexa-camera-health/specs/single-holder-home-account/spec.md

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


def test_tool_profiles_keep_change_requests_on_the_verified_holder_profile() -> None:
    """V1 permits holder-owned changes and excludes change tools from system sessions."""
    assert set(profiles()) == {
        ("holder", False, False),
        ("holder", False, True),
        ("holder", True, False),
        ("holder", True, True),
        ("system_agent", False, False),
    }
    for role, can_look_in, is_person_at_home in profiles():
        tools = list_profile_tools(role, can_look_in, is_person_at_home)
        names = [tool.name for tool in tools]
        assert set(names) <= {"home_read", "camera_check", "media_get", "change"}
        if role in {"holder", "system_agent"}:
            assert set(names) == {"home_read", "camera_check", "media_get"} | (
                {"change"} if role == "holder" else set()
            )
        else:
            assert names == []


def test_camera_input_schema_and_home_views_exclude_cut_workflows() -> None:
    """Home views exclude circles and check-in or emergency workflows."""
    holder_tools = cast(
        dict[str, Any],
        {tool["name"]: tool for tool in tool_contract("holder", False, False)},
    )
    camera_device = holder_tools["camera_check"]["inputSchema"]["properties"]["device"]
    assert camera_device == {
        "type": "string",
        "description": "Camera short ref such as cam-1, or all.",
    }
    assert set(holder_tools) <= {"home_read", "camera_check", "media_get", "change"}
    change_schema = holder_tools["change"]["inputSchema"]["properties"]["changes"]
    assert change_schema["items"]["properties"]["type"]["enum"] == [
        "set_look_in_pause",
        "set_away",
        "set_camera_checks",
        "set_camera_virtual_sensors",
        "set_alert_preferences",
        "set_package_wait_hours",
        "set_watch",
        "set_nightly_sweep",
        "set_storm_check",
    ]
    assert holder_tools["camera_check"]["inputSchema"]["properties"]["device"]["type"] == "string"
    assert "circle" not in holder_tools["home_read"]["inputSchema"]["properties"]["view"]["enum"]
    assert "check-in" not in holder_tools["home_read"]["description"]
    assert "emergency" not in holder_tools["home_read"]["description"]


def test_checked_in_contract_matches_generator_and_holder_token_budget() -> None:
    """The tracked JSON is generated output and the V1 holder tools stay bounded."""
    contract_path = Path(__file__).parents[1] / "evals" / "suresight-mcp-tools.json"
    checked_in = json.loads(contract_path.read_text(encoding="utf-8"))
    assert checked_in == contract_artifact()

    holder_tools = tool_contract("holder", False, False)
    serialized_tools_list = json.dumps(
        {"tools": holder_tools},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    token_count = len(tiktoken.get_encoding("cl100k_base").encode(serialized_tools_list))
    assert token_count <= 2200
