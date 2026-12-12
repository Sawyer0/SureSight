"""Deterministic Draft 3.8 tool definitions for each permission profile."""

from __future__ import annotations

import json
from pathlib import Path

from fastmcp.tools.base import Tool
from services.mcp.tool_roles import MESSAGE_TYPES_BY_ROLE
from services.mcp.tool_schema import ToolName, input_schema_for

from mcp.types import ToolAnnotations
from suresight_core.authz.session_tokens import SessionRole
from suresight_core.changes.contracts import allowed_change_types

_TOOL_ORDER: tuple[ToolName, ...] = (
    "home_read",
    "media_get",
    "change",
    "message_send",
    "check_in_act",
    "emergency_act",
    "camera_check",
)
_CAMERA_ROLES = frozenset({"holder"})
_ACCESS_ROLES = frozenset({"holder", "manager", "circle_member"})
_SYSTEM_PROFILE: tuple[SessionRole, bool, bool] = ("system_agent", False, False)
_HUMAN_PROFILES: tuple[tuple[SessionRole, bool, bool], ...] = (
    ("holder", False, False),
    ("holder", False, True),
    ("holder", True, False),
    ("holder", True, True),
    ("manager", False, False),
    ("manager", False, True),
    ("manager", True, False),
    ("manager", True, True),
    ("circle_member", False, False),
    ("circle_member", False, True),
    ("circle_member", True, False),
    ("circle_member", True, True),
)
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


def list_profile_tools(
    role: SessionRole, can_look_in: bool, is_person_at_home: bool = False
) -> list[Tool]:
    """Return fresh FastMCP definitions in stable order for one role profile."""
    selected: list[ToolName] = [
        name for name in _TOOL_ORDER if _tool_allowed(name, role, can_look_in, is_person_at_home)
    ]
    return [_build_tool(name, role, is_person_at_home) for name in selected]


def tool_contract(
    role: SessionRole, can_look_in: bool, is_person_at_home: bool = False
) -> list[dict[str, object]]:
    """Return the serialized MCP tool definitions used by contract generation."""
    return [
        tool.to_mcp_tool().model_dump(mode="json", by_alias=True, exclude_none=True)
        for tool in list_profile_tools(role, can_look_in, is_person_at_home)
    ]


def profiles() -> tuple[tuple[SessionRole, bool, bool], ...]:
    """Return every access, look-in, and resident profile in deterministic order."""
    return _HUMAN_PROFILES + (_SYSTEM_PROFILE,)


def contract_artifact() -> dict[str, object]:
    """Serialize all role profiles in the checked-in Draft 3.8 contract format."""
    return {
        "draft": "3.8",
        "profiles": {
            f"{role}|{str(can_look_in).lower()}|{str(is_person_at_home).lower()}": {
                "role": role,
                "can_look_in": can_look_in,
                "is_person_at_home": is_person_at_home,
                "tools": tool_contract(role, can_look_in, is_person_at_home),
            }
            for role, can_look_in, is_person_at_home in profiles()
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


def _tool_allowed(
    name: ToolName,
    role: SessionRole,
    can_look_in: bool,
    is_person_at_home: bool,
) -> bool:
    """Apply the fixed role matrix and camera permission rule."""
    if name == "home_read":
        return True
    if name == "media_get":
        return (
            role == "holder"
            or is_person_at_home
            or (role in {"manager", "circle_member"} and can_look_in)
        )
    if name == "change":
        return bool(allowed_change_types(role, is_person_at_home))
    if name == "message_send":
        return role in MESSAGE_TYPES_BY_ROLE
    if name == "check_in_act":
        return True
    if name == "emergency_act":
        return role in {*_ACCESS_ROLES, "system_agent"}
    if name == "camera_check":
        return (
            role in _CAMERA_ROLES
            or is_person_at_home
            or (role in {"manager", "circle_member"} and can_look_in)
        )
    return False


def _build_tool(name: ToolName, role: SessionRole, is_person_at_home: bool) -> Tool:
    """Build one role-specific MCP definition from its concise input schema."""
    schema = input_schema_for(name, role, is_person_at_home)
    description = _DESCRIPTIONS[name]
    if name == "change":
        allowed_changes = allowed_change_types(role, is_person_at_home)
        description = (
            f"{description} Allowed types: {', '.join(allowed_changes)}. "
            "set_daily_check_in uses an Alexa ContactSensor routine as primary when enabled; "
            "the Alexa Reminders API remains the backup."
        )
        if "set_camera_virtual_sensors" in allowed_changes:
            if is_person_at_home:
                description += " Resident camera-view preferences are applied directly and audited."
            else:
                description += (
                    " set_camera_virtual_sensors requires approval from a different accepted "
                    "holder or manager."
                )
        if "set_camera_event_checks" in allowed_changes:
            description += (
                " set_camera_event_checks uses fixed person/vehicle scene questions, requires "
                "active unpaused look-in consent, and needs approval from a different holder "
                "or manager."
            )
        independent_types = {
            "invite_person_at_home",
            "invite_member",
            "set_manager",
            "set_person_at_home",
            "set_look_in_access",
        }
        if independent_types.intersection(allowed_changes):
            description += (
                " Invitations, manager changes, resident-status assignments, and look-in access "
                "changes require approval from a different accepted holder or manager."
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
