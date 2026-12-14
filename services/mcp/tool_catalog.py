"""Deterministic Draft 3.8 tool definitions for each permission profile."""

from __future__ import annotations

import json
from pathlib import Path

from fastmcp.tools.base import Tool
from services.mcp.tool_schema import ToolName, input_schema_for

from mcp.types import ToolAnnotations
from suresight_core.authz.session_tokens import SessionRole
from suresight_core.changes.contracts import allowed_change_types

_TOOL_ORDER: tuple[ToolName, ...] = (
    "home_read",
    "media_get",
    "change",
    "camera_check",
)
_CAMERA_ROLES = frozenset({"holder"})
_SYSTEM_PROFILE: tuple[SessionRole, bool, bool] = ("system_agent", False, False)
_HUMAN_PROFILES: tuple[tuple[SessionRole, bool, bool], ...] = (
    ("holder", False, False),
    ("holder", False, True),
    ("holder", True, False),
    ("holder", True, True),
)
_DESCRIPTIONS: dict[str, str] = {
    "home_read": (
        "Read camera and home setup, status, supported events, and recent activity. "
        "No media or writes."
    ),
    "media_get": "Get a recorded snapshot or short clip. Never returns a live view or image bytes.",
    "change": (
        "Submit account-holder-owned setting or schedule changes. The saved review preference "
        "controls whether a request needs review or an allowlisted routine setting applies "
        "directly. Resolve camera names to short refs with home_read; never invent a camera ref."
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
    """Return holder permission profiles and the internal system profile."""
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
    del can_look_in, is_person_at_home
    if role not in _CAMERA_ROLES | {"system_agent"}:
        return False
    if name == "change":
        return role == "holder" and bool(allowed_change_types(role))
    return name in _TOOL_ORDER


def _build_tool(name: ToolName, role: SessionRole, is_person_at_home: bool) -> Tool:
    """Build one role-specific MCP definition from its concise input schema."""
    schema = input_schema_for(name, role, is_person_at_home)
    description = _DESCRIPTIONS[name]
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
