"""Tests for bounded OpenSpec distributed-tracing-and-telemetry metrics."""

from services.agent.metrics import AgentMetrics


def test_agent_error_metrics_bound_tool_names_and_error_codes() -> None:
    metrics = AgentMetrics()

    metrics.observe_tool_error("unregistered-tool-1", "PRIVATE_ERROR_1")
    metrics.observe_tool_error("unregistered-tool-2", "PRIVATE_ERROR_2")

    assert metrics.snapshot()["mcp_tool_errors_total"] == {"unknown|INTERNAL_ERROR": 2}
