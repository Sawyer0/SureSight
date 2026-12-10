"""Bounded in-process agent observations with no member or home labels."""

from __future__ import annotations

from collections import Counter
from threading import Lock


class AgentMetrics:
    """Keep bounded-cardinality MCP tool timings and error totals."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._durations: dict[tuple[str, str], list[float]] = {}
        self._errors: Counter[tuple[str, str]] = Counter()

    def observe_tool(self, tool: str, outcome: str, duration_seconds: float) -> None:
        """Record one tool duration and increment its error code when applicable."""
        if duration_seconds < 0 or outcome not in {"success", "error"}:
            raise ValueError("Invalid MCP tool observation")
        with self._lock:
            values = self._durations.setdefault((tool, outcome), [])
            values.append(duration_seconds)
            if len(values) > 1000:
                del values[:-1000]

    def observe_tool_error(self, tool: str, code: str) -> None:
        """Increment a bounded tool/error-code counter."""
        bounded_code = code if code.isupper() and len(code) <= 40 else "UNKNOWN"
        with self._lock:
            self._errors[(tool, bounded_code)] += 1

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
