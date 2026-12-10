"""Bounded in-process agent observations with no member or home labels."""

from __future__ import annotations

from collections import Counter
from threading import Lock

from suresight_core.domain.errors import ERROR_DISPOSITIONS
from suresight_core.telemetry import bounded_metric_attributes, create_counter, create_histogram


class AgentMetrics:
    """Keep bounded-cardinality MCP tool timings and error totals."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._durations: dict[tuple[str, str], list[float]] = {}
        self._errors: Counter[tuple[str, str]] = Counter()
        self._otel_tool_calls = create_counter("suresight_mcp_tool_calls_total")
        self._otel_tool_duration = create_histogram("suresight_mcp_tool_duration_seconds", "s")
        self._otel_tool_errors = create_counter("suresight_mcp_tool_errors_total")

    def observe_tool(self, tool: str, outcome: str, duration_seconds: float) -> None:
        """Record one tool duration and increment its error code when applicable."""
        if duration_seconds < 0 or outcome not in {"success", "error"}:
            raise ValueError("Invalid MCP tool observation")
        selected_tool = _bounded_tool_name(tool)
        attributes = bounded_metric_attributes(
            {"tool_name": selected_tool, "result": outcome, "service_name": "agent"}
        )
        self._otel_tool_calls.add(1, attributes)
        self._otel_tool_duration.record(duration_seconds, attributes)
        with self._lock:
            values = self._durations.setdefault((selected_tool, outcome), [])
            values.append(duration_seconds)
            if len(values) > 1000:
                del values[:-1000]

    def observe_tool_error(self, tool: str, code: str) -> None:
        """Increment a bounded tool/error-code counter."""
        selected_tool = _bounded_tool_name(tool)
        bounded_code = code if code in ERROR_DISPOSITIONS else "INTERNAL_ERROR"
        attributes = bounded_metric_attributes(
            {"tool_name": selected_tool, "error_code": bounded_code, "service_name": "agent"}
        )
        self._otel_tool_errors.add(1, attributes)
        with self._lock:
            self._errors[(selected_tool, bounded_code)] += 1

    def snapshot(self) -> dict[str, object]:
        """Return copy-only observations with stable tool/outcome labels."""
        with self._lock:
            return {
                "mcp_tool_duration_seconds": {
                    f"{tool}|{outcome}": tuple(values)
                    for (tool, outcome), values in self._durations.items()
                },
                "mcp_tool_errors_total": {
                    f"{tool}|{code}": count for (tool, code), count in self._errors.items()
                },
            }


def _bounded_tool_name(tool: str) -> str:
    """Collapse unexpected tool names to one bounded metric series."""
    return (
        tool
        if tool
        in {"change", "check_in_act", "emergency_act", "home_read", "camera_check", "media_get"}
        else "unknown"
    )
