"""Tests for OpenSpec distributed-tracing-and-telemetry correlation safeguards."""

import json
from contextlib import contextmanager
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from suresight_core import telemetry
from suresight_core.telemetry import (
    JsonLogFormatter,
    RequestCorrelationMiddleware,
    bounded_metric_attributes,
    create_counter,
    create_histogram,
    current_request_id,
    current_trace_id,
    internal_trace_headers,
    span_link_for_traceparent,
    trace_context_for_parent,
    worker_job_span,
)


@pytest.mark.asyncio
async def test_request_correlation_requires_ulid_and_returns_it() -> None:
    app = FastAPI()
    app.add_middleware(
        RequestCorrelationMiddleware,
        service_name="api",
        request_counter=create_counter("test_http_requests_total"),
        request_duration=create_histogram("test_http_request_duration_seconds", "s"),
    )

    @app.get("/readyz")
    async def readyz() -> dict[str, str]:
        return {"status": "ready"}

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        response = await client.get(
            "/readyz", headers={"X-Request-ID": "01ARZ3NDEKTSV4RRFFQ69G5FAV"}
        )
        invalid = await client.get("/readyz", headers={"X-Request-ID": "bad"})

    assert response.status_code == 200
    assert response.headers["X-Request-ID"] == "01ARZ3NDEKTSV4RRFFQ69G5FAV"
    assert invalid.status_code == 400
    assert invalid.json()["code"] == "VALIDATION"
    assert len(invalid.headers["X-Request-ID"]) == 26


def test_trace_context_can_start_as_child_or_link() -> None:
    traceparent = "00-0123456789abcdef0123456789abcdef-0123456789abcdef-01"

    assert trace_context_for_parent(traceparent) is not None
    assert span_link_for_traceparent(traceparent) is not None
    assert trace_context_for_parent(None) is None
    assert span_link_for_traceparent(None) is None


def test_worker_job_span_uses_parent_for_immediate_work_and_link_for_delayed_work(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Delayed work links to producers; immediate work continues the producer trace."""
    calls: list[dict[str, Any]] = []

    class FakeSpan:
        def set_attribute(self, name: str, value: object) -> None:
            calls[-1].setdefault("attributes", {})[name] = value

    class FakeTracer:
        @contextmanager
        def start_as_current_span(self, name: str, **kwargs: Any) -> Any:
            calls.append({"name": name, **kwargs})
            yield FakeSpan()

    def get_tracer(_name: str) -> FakeTracer:
        return FakeTracer()

    monkeypatch.setattr(telemetry.trace, "get_tracer", get_tracer)
    traceparent = "00-0123456789abcdef0123456789abcdef-0123456789abcdef-01"

    with worker_job_span(
        "01ARZ3NDEKTSV4RRFFQ69G5FAV",
        traceparent,
        delayed=False,
        operation="worker.job.process",
        job_kind="camera_look",
    ):
        pass
    with worker_job_span(
        "01ARZ3NDEKTSV4RRFFQ69G5FAV",
        traceparent,
        delayed=True,
        operation="worker.job.process",
        job_kind="nightly_sweep",
    ):
        pass

    assert calls[0]["context"] is not None
    assert calls[0]["links"] == []
    assert calls[1]["context"] is None
    assert len(calls[1]["links"]) == 1
    assert calls[1]["links"][0].context.trace_id == int("0123456789abcdef0123456789abcdef", 16)


@pytest.mark.asyncio
async def test_internal_http_hop_preserves_trace_and_request_ids() -> None:
    downstream = FastAPI()
    downstream.add_middleware(
        RequestCorrelationMiddleware,
        service_name="mcp",
        request_counter=create_counter("test_mcp_http_requests_total"),
        request_duration=create_histogram("test_mcp_http_request_duration_seconds", "s"),
    )

    @downstream.get("/trace")
    async def receive_trace() -> dict[str, str | None]:
        return {
            "request_id": current_request_id(),
            "trace_id": current_trace_id(),
        }

    upstream = FastAPI()
    upstream.add_middleware(
        RequestCorrelationMiddleware,
        service_name="api",
        request_counter=create_counter("test_api_http_requests_total"),
        request_duration=create_histogram("test_api_http_request_duration_seconds", "s"),
    )

    @upstream.get("/hop")
    async def send_trace() -> dict[str, str | None]:
        async with AsyncClient(
            transport=ASGITransport(app=downstream), base_url="http://mcp"
        ) as client:
            response = await client.get("/trace", headers=internal_trace_headers())
        return response.json()

    request_id = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
    traceparent = "00-0123456789abcdef0123456789abcdef-0123456789abcdef-01"
    async with AsyncClient(transport=ASGITransport(app=upstream), base_url="http://api") as client:
        response = await client.get(
            "/hop", headers={"X-Request-ID": request_id, "traceparent": traceparent}
        )

    assert response.status_code == 200
    assert response.json() == {
        "request_id": request_id,
        "trace_id": "0123456789abcdef0123456789abcdef",
    }


def test_metric_attributes_drop_unbounded_identifier_labels() -> None:
    selected = bounded_metric_attributes(
        {
            "service_name": "worker",
            "loop_name": "job_loop",
            "tool_name": "message_send",
            "home_id": "high-cardinality-home-id",
            "request_id": "01ARZ3NDEKTSV4RRFFQ69G5FAV",
        }
    )

    assert selected == {
        "service_name": "worker",
        "loop_name": "job_loop",
        "tool_name": "message_send",
    }


def test_metric_attributes_accept_alexa_change_report_job_kind() -> None:
    assert bounded_metric_attributes({"job_kind": "alexa_change_report"}) == {
        "job_kind": "alexa_change_report"
    }


def test_json_log_formatter_redacts_secrets_and_contact_fields() -> None:
    import logging

    record = logging.LogRecord(
        name="test",
        level=logging.ERROR,
        pathname="test.py",
        lineno=1,
        msg="failed for person@example.com Bearer abc.def",
        args=(),
        exc_info=None,
    )
    record.request_id = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
    record.error_code = "INTERNAL_ERROR"
    record.exception = "failed with signed url https://example.test/a?X-Amz-Signature=secret"
    record.job_id = 42
    record.confirmation_id = "confirmation-1"

    payload = json.loads(JsonLogFormatter().format(record))

    assert "person@example.com" not in payload["message"]
    assert "abc.def" not in payload["message"]
    assert "[REDACTED]" not in payload["timestamp"]
    assert payload["request_id"] == "01ARZ3NDEKTSV4RRFFQ69G5FAV"
    assert payload["error_code"] == "INTERNAL_ERROR"
    assert payload["exception"] == "failed with signed url [REDACTED]"
    assert payload["job_id"] == 42
    assert payload["confirmation_id"] == "confirmation-1"
