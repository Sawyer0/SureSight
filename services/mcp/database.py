"""Role-separated PostgreSQL pool routing for MCP tool execution."""

from __future__ import annotations

from psycopg_pool import ConnectionPool

from suresight_core.db.pools import create_read_pool, create_write_pool

_READ_TOOLS = frozenset({"home_read", "media_get", "camera_check"})
_WRITE_TOOLS = frozenset({"change", "message_send", "check_in_act", "emergency_act"})


class ToolDatabasePools:
    """Own read and write pools and route each known tool to its least privilege role."""

    def __init__(self, readonly_dsn: str, readwrite_dsn: str) -> None:
        """Create pools using explicitly configured role-specific DSNs."""
        self.readonly = create_read_pool(readonly_dsn)
        self.readwrite = create_write_pool(readwrite_dsn)

    def for_tool(self, name: str) -> ConnectionPool:
        """Return the pool assigned to a tool or reject unknown tool names."""
        if name in _READ_TOOLS:
            return self.readonly
        if name in _WRITE_TOOLS:
            return self.readwrite
        raise ValueError(f"No database role is configured for MCP tool: {name}")

    def close(self) -> None:
        """Close both pools during MCP process shutdown."""
        self.readonly.close()
        self.readwrite.close()
