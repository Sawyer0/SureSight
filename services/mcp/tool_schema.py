"""Strict JSON schemas for role-filtered SureSight MCP tools."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Literal

from services.mcp.tool_roles import MESSAGE_TYPES_BY_ROLE

from suresight_core.authz.session_tokens import SessionRole
from suresight_core.changes.contracts import allowed_change_types

ToolName = Literal[
    "home_read",
    "media_get",
    "change",
    "message_send",
    "check_in_act",
    "emergency_act",
    "camera_check",
]


def input_schema_for(
    name: ToolName, role: SessionRole, is_person_at_home: bool = False
) -> dict[str, object]:
    """Create the strict JSON input schema for one tool and role profile."""
    if name == "home_read":
        views = home_views_for_role(role, is_person_at_home)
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
            },
            ("kind", "device"),
        )
    if name == "change":
        change_types = allowed_change_types(role, is_person_at_home)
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
                "message": _enum_schema(MESSAGE_TYPES_BY_ROLE[role]),
                "vars": {"type": "object"},
            },
            ("to", "message"),
        )
    if name == "check_in_act":
        action_options = {
            "holder": ("claim", "close", "start"),
            "manager": ("claim", "close", "start"),
            "circle_member": ("claim", "close"),
            "system_agent": ("escalate",),
        }[role]
        if is_person_at_home and role != "system_agent":
            action_options = (*action_options, "answer", "consent")
        return _object_schema(
            {
                "home_id": _string_schema(),
                "action": _enum_schema(action_options),
                "check_in": _string_schema(),
                "answer": _enum_schema(("okay", "help", "later", "away")),
                "purpose": _enum_schema(("check_ins", "look_in")),
                "accepted": {"type": "boolean"},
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


def home_views_for_role(
    role: SessionRole, is_person_at_home: bool = False
) -> tuple[str, ...]:
    """Return the view options visible to one access level and resident flag."""
    if role in {"holder", "manager", "system_agent"}:
        return ("changes", "circle", "events", "overview", "settings", "setup")
    if is_person_at_home:
        return ("circle", "events", "overview", "setup")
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
