"""Deterministic Draft 3.8 tool definitions for each permission profile."""

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path
from typing import Literal

from fastmcp.tools.tool import Tool

from mcp.types import ToolAnnotations
from suresight_core.authz.session_tokens import SessionRole

ToolName = Literal[
    "home_read",
    "media_get",
    "change",
    "message_send",
    "check_in_act",
    "emergency_act",
    "camera_check",
]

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
_CHANGE_TYPES: tuple[str, ...] = (
    "invite_person_at_home",
    "invite_member",
    "update_member",
    "remove_member",
    "set_manager",
    "set_escalation_order",
    "set_daily_check_in",
    "set_look_in_access",
    "set_look_in_pause",
    "set_media_sharing",
    "set_away",
    "set_camera_checks",
    "set_alert_preferences",
    "invite_family_home",
    "undo",
    "export_data",
    "delete_all_data",
    "set_watch",
    "set_nightly_sweep",
    "set_storm_check",
)
_CHANGE_TYPES_BY_ROLE: dict[str, tuple[str, ...]] = {
    "holder": _CHANGE_TYPES,
    "manager": tuple(
        kind
        for kind in _CHANGE_TYPES
        if kind
        not in {
            "set_manager",
            "set_look_in_access",
            "set_look_in_pause",
            "invite_family_home",
            "delete_all_data",
        }
    ),
    "person_at_home": (
        "remove_member",
        "set_look_in_pause",
        "set_away",
        "set_alert_preferences",
        "undo",
        "export_data",
    ),
    "circle_member": ("remove_member", "set_alert_preferences", "export_data"),
}
_MESSAGE_TYPES_BY_ROLE: dict[str, tuple[str, ...]] = {
    "holder": ("link_ring", "relink_ring", "accept_role", "verify_channel", "setup_nudge"),
    "manager": ("accept_role", "verify_channel", "setup_nudge"),
    "system_agent": (
        "link_ring",
        "relink_ring",
        "accept_role",
        "verify_channel",
        "setup_nudge",
        "trial_ending",
        "payment_failed",
        "ring_link_lapsed",
        "weekly_report",
        "camera_problem_fyi",
        "change_applied",
    ),
}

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
        return role in _CHANGE_TYPES_BY_ROLE
    if name == "message_send":
        return role in _MESSAGE_TYPES_BY_ROLE
    if name == "check_in_act":
        return True
    if name == "emergency_act":
        return role in {"holder", "manager", "circle_member", "system_agent"}
    if name == "camera_check":
        return role in _CAMERA_ROLES or (role in {"manager", "circle_member"} and can_look_in)
    return False


def _build_tool(name: ToolName, role: SessionRole) -> Tool:
    """Build one role-specific MCP definition from its concise input schema."""
    schema = _input_schema(name, role)
    description = _DESCRIPTIONS[name]
    if name == "change":
        allowed_changes = _CHANGE_TYPES_BY_ROLE[role]
        description = (
            f"{description} Allowed types: {', '.join(allowed_changes)}. "
            "set_daily_check_in uses the Alexa Reminders API, not an Alexa routine."
        )
    if name == "message_send":
        allowed_messages = _MESSAGE_TYPES_BY_ROLE[role]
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
        readOnlyHint=name in {"home_read", "media_get"},
        destructiveHint=name == "change",
        openWorldHint=name not in {"home_read"},
    )


def _input_schema(name: ToolName, role: SessionRole) -> dict[str, object]:
    """Create the strict JSON input schema for one tool and role profile."""
    if name == "home_read":
        views = _home_views(role)
        return _object_schema(
            {
                "home_id": _string_schema(),
                "view": _enum_schema(views),
                "since": _string_schema(),
                "limit": {"type": "integer", "minimum": 1, "maximum": 25, "default": 10},
                "cursor": _string_schema(),
                "detail": _enum_schema(("brief", "full"), default="brief"),
            },
            ("home_id", "view"),
        )
    if name == "media_get":
        return _object_schema(
            {
                "kind": _enum_schema(("clip", "snapshot")),
                "device": _string_schema(),
                "at": _string_schema(),
                "start": _string_schema(),
                "duration_seconds": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 60,
                    "default": 20,
                },
                "question": _string_schema(maximum=300),
            },
            ("kind", "device"),
        )
    if name == "change":
        change_types = _CHANGE_TYPES_BY_ROLE[role]
        return _object_schema(
            {
                "home_id": _string_schema(),
                "changes": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 5,
                    "items": {
                        "type": "object",
                        "properties": {
                            "type": _enum_schema(change_types),
                            "params": {"type": "object"},
                        },
                        "required": ["type", "params"],
                        "additionalProperties": False,
                    },
                },
            },
            ("home_id", "changes"),
        )
    if name == "message_send":
        return _object_schema(
            {
                "to": _string_schema(),
                "message": _enum_schema(_MESSAGE_TYPES_BY_ROLE[role]),
                "vars": {"type": "object"},
            },
            ("to", "message"),
        )
    if name == "check_in_act":
        action_options = {
            "holder": ("claim", "close", "start"),
            "manager": ("claim", "close", "start"),
            "person_at_home": ("answer",),
            "circle_member": ("claim", "close"),
            "system_agent": ("start", "escalate"),
        }[role]
        return _object_schema(
            {
                "home_id": _string_schema(),
                "action": _enum_schema(action_options),
                "check_in": _string_schema(),
                "answer": _enum_schema(("okay", "help", "later")),
                "outcome": _enum_schema(("fine", "helped", "false_alarm", "other")),
                "note": _string_schema(maximum=280),
            },
            ("home_id", "action"),
        )
    if name == "emergency_act":
        action_options = ("send",) if role == "system_agent" else ("claim", "close")
        return _object_schema(
            {
                "home_id": _string_schema(),
                "action": _enum_schema(action_options),
                "emergency": _string_schema(),
                "kind": _enum_schema(("check_in_missed", "check_in_help", "camera_dark_no_answer")),
                "related": _string_schema(),
                "attach": _enum_schema(("none", "before_after", "latest_clip"), default="none"),
                "outcome": _enum_schema(("fine", "helped", "false_alarm", "other")),
                "note": _string_schema(maximum=500),
            },
            ("home_id", "action"),
        )
    if name == "camera_check":
        return _object_schema(
            {
                "device": {
                    "type": "string",
                    "description": "Camera short ref such as cam-1, or all.",
                },
                "question": _string_schema(maximum=300),
            },
            ("device",),
        )
    raise ValueError(f"Unsupported MCP tool: {name}")


def _home_views(role: SessionRole) -> tuple[str, ...]:
    """Return the view options visible to one role."""
    if role in {"holder", "manager", "system_agent"}:
        return ("changes", "circle", "events", "overview", "settings", "setup")
    if role == "person_at_home":
        return ("changes", "events", "overview", "settings")
    return ("circle", "events", "overview")


def _object_schema(
    properties: dict[str, object],
    required: Iterable[str],
) -> dict[str, object]:
    """Build a closed JSON object schema for tool inputs."""
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }


def _string_schema(maximum: int | None = None) -> dict[str, object]:
    """Create a string schema, optionally with a maximum length."""
    schema: dict[str, object] = {"type": "string"}
    if maximum is not None:
        schema["maxLength"] = maximum
    return schema


def _enum_schema(values: Iterable[str], default: str | None = None) -> dict[str, object]:
    """Create a stable string enum schema with an optional default."""
    schema: dict[str, object] = {"type": "string", "enum": list(values)}
    if default is not None:
        schema["default"] = default
    return schema
