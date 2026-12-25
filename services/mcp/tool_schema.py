"""Strict JSON schemas for role-filtered SureSight MCP tools."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Literal

from suresight_core.authz.session_tokens import SessionRole
from suresight_core.changes.contracts import allowed_change_types

ToolName = Literal[
    "home_read",
    "media_get",
    "change",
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
                            "type": _enum_schema(allowed_change_types(role)),
                            "params": {
                                "type": "object",
                                "description": (
                                    "For set_camera_virtual_sensors, use device_id from a camera "
                                    "short ref returned by home_read and set package_watch_enabled "
                                    "and/or is_solar. Package analysis regions are selected "
                                    "automatically. For set_package_wait_hours, set "
                                    "package_wait_hours to an integer from 1 to 24."
                                ),
                            },
                        },
                        "required": ["type", "params"],
                        "additionalProperties": False,
                    },
                },
            },
            ("home_id", "changes"),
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


def home_views_for_role(role: SessionRole, is_person_at_home: bool = False) -> tuple[str, ...]:
    """Return the view options visible to the holder or internal system agent."""
    if role in {"holder", "system_agent"}:
        return ("events", "overview", "settings", "setup")
    return ()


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
