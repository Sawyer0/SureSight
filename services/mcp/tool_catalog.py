"""Deterministic Draft 3.8 tool definitions for each permission profile."""

from __future__ import annotations

import json
from pathlib import Path

from fastmcp.tools.base import Tool
from services.mcp.tool_roles import MESSAGE_TYPES_BY_ROLE
from services.mcp.tool_schema import ToolName, input_schema_for

from mcp.types import ToolAnnotations
from suresight_core.authz.session_tokens import SessionRole
from suresight_core.changes.contracts import CHANGE_TYPES_BY_ROLE

_TOOL_ORDER: tuple[ToolName, ...] = (
    "home_read",
    "media_get",
    "change",
    "message_send",
    "check_in_act",
    "emergency_act",
    "camera_check",
)
_CAMERA_ROLES = frozenset({"holder", "person_at_home"})
_READ_ROLES = frozenset({"holder", "manager", "person_at_home", "circle_member"})
_DESCRIPTIONS: dict[str, str] = {
    "home_read": (
        "Read setup, overview, events, circle, settings, or recent changes. No media or writes."
    ),
    "media_get": "Get a recorded snapshot or short clip. Never returns a live view or image bytes.",
    "change": (
        "Propose up to five changes. SureSight gets the required approval; "
        "the agent never supplies it."
    ),
    "message_send": (
        "Send one fixed setup link or templated note to a person. No free text or emergencies."
    ),
    "check_in_act": "Answer, claim, close, start, or escalate a check-in; timers run in code.",
    "emergency_act": (
        "Claim or close an emergency, or send one as the system agent. Nothing is spoken at home."
    ),
    "camera_check": (
        "Look through a live camera and answer only what is visible, never who a person is."
    ),
}


def list_profile_tools(role: SessionRole, can_look_in: bool) -> list[Tool]:
    """Return fresh FastMCP definitions in stable order for one role profile."""
    selected: list[ToolName] = [
        name for name in _TOOL_ORDER if _tool_allowed(name, role, can_look_in)
    ]
    return [_build_tool(name, role) for name in selected]


def tool_contract(role: SessionRole, can_look_in: bool) -> list[dict[str, object]]:
    """Return the serialized MCP tool definitions used by contract generation."""
    return [
        tool.to_mcp_tool().model_dump(mode="json", by_alias=True, exclude_none=True)
        for tool in list_profile_tools(role, can_look_in)
    ]


def profiles() -> tuple[tuple[SessionRole, bool], ...]:
    """Return every valid role and look-in profile in deterministic order."""
    return (
        ("holder", False),
        ("holder", True),
        ("manager", False),
        ("manager", True),
        ("person_at_home", False),
        ("person_at_home", True),
        ("circle_member", False),
        ("circle_member", True),
        ("system_agent", False),
        ("system_agent", True),
    )


def contract_artifact() -> dict[str, object]:
    """Serialize all role profiles in the checked-in Draft 3.8 contract format."""
    return {
        "draft": "3.8",
        "profiles": {
            f"{role}|{str(can_look_in).lower()}": {
                "role": role,
                "can_look_in": can_look_in,
                "tools": tool_contract(role, can_look_in),
            }
            for role, can_look_in in profiles()
        },
    }


def write_contract(path: Path | None = None) -> Path:
    """Write the generated contract to its default project-relative path."""
    target = path or Path(__file__).parents[2] / "evals" / "suresight-mcp-tools.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(contract_artifact(), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return target


def _tool_allowed(name: ToolName, role: SessionRole, can_look_in: bool) -> bool:
    """Apply the fixed role matrix and camera permission rule."""
    if name == "home_read":
        return True
    if name == "media_get":
        return role in _READ_ROLES
    if name == "change":
        return bool(CHANGE_TYPES_BY_ROLE[role])
    if name == "message_send":
        return role in MESSAGE_TYPES_BY_ROLE
    if name == "check_in_act":
        return True
    if name == "emergency_act":
        return role in {"holder", "manager", "circle_member", "system_agent"}
    if name == "camera_check":
        return role in _CAMERA_ROLES or (role in {"manager", "circle_member"} and can_look_in)
    return False


def _build_tool(name: ToolName, role: SessionRole) -> Tool:
    """Build one role-specific MCP definition from its concise input schema."""
    schema = input_schema_for(name, role)
    description = _DESCRIPTIONS[name]
    if name == "change":
        allowed_changes = CHANGE_TYPES_BY_ROLE[role]
        description = (
            f"{description} Allowed types: {', '.join(allowed_changes)}. "
            "set_daily_check_in uses an Alexa ContactSensor routine as primary when enabled; "
            "the Alexa Reminders API remains the backup."
        )
        if "set_camera_virtual_sensors" in allowed_changes:
            description += (
                " set_camera_virtual_sensors requires approval from a different accepted "
                "holder or manager."
            )
    if name == "message_send":
        allowed_messages = MESSAGE_TYPES_BY_ROLE[role]
        description = f"{description} Message types: {', '.join(allowed_messages)}."
    annotations = _tool_annotations(name)
    return Tool.model_validate(
        {
            "name": name,
            "description": description,
            "parameters": schema,
            "annotations": annotations,
        }
    )


def _tool_annotations(name: ToolName) -> ToolAnnotations:
    """Return the advisory MCP tool hints from Draft 3.8."""
    return ToolAnnotations(
        read_only_hint=name in {"home_read", "media_get"},
        destructive_hint=name == "change",
        open_world_hint=name != "home_read",
    )
