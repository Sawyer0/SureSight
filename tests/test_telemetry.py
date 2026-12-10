"""Tests for OpenSpec distributed-tracing-and-telemetry correlation safeguards."""

import json

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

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
            "home_id": "high-cardinality-home-id",
            "request_id": "01ARZ3NDEKTSV4RRFFQ69G5FAV",
        }
    )

    assert selected == {"service_name": "worker", "loop_name": "job_loop"}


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

    payload = json.loads(JsonLogFormatter().format(record))

    assert "person@example.com" not in payload["message"]
    assert "abc.def" not in payload["message"]
    assert payload["request_id"] == "01ARZ3NDEKTSV4RRFFQ69G5FAV"
    assert payload["error_code"] == "INTERNAL_ERROR"
