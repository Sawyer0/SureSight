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
    RequestIdSpanProcessor,
    TrackingLogExporter,
    bind_request_id,
    bounded_metric_attributes,
    configure_psycopg_instrumentation,
    create_counter,
    create_histogram,
    current_request_id,
    current_trace_id,
    exporter_health_observations,
    exporter_health_snapshot,
    internal_trace_headers,
    span_link_for_traceparent,
    trace_context_for_parent,
    validate_telemetry_configuration,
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


@pytest.mark.parametrize("invalid_level", ["TRACE", "debug", "NOTSET", "WARN", "FATAL"])
def test_log_output_sets_root_level_and_rejects_unsupported_names(invalid_level: str) -> None:
    previous = telemetry.logging.getLogger().level
    previous_httpx = telemetry.logging.getLogger("httpx").level
    previous_httpcore = telemetry.logging.getLogger("httpcore").level
    try:
        telemetry.configure_service_telemetry(FastAPI(), "test", None, None, "DEBUG")
        assert telemetry.logging.getLogger().level == telemetry.logging.DEBUG
        assert telemetry.logging.getLogger("httpx").level == telemetry.logging.WARNING
        assert telemetry.logging.getLogger("httpcore").level == telemetry.logging.WARNING
        with pytest.raises(ValueError, match="SURESIGHT_LOG_LEVEL"):
            telemetry.configure_service_telemetry(FastAPI(), "test", None, None, invalid_level)
    finally:
        telemetry.logging.getLogger().setLevel(previous)
        telemetry.logging.getLogger("httpx").setLevel(previous_httpx)
        telemetry.logging.getLogger("httpcore").setLevel(previous_httpcore)


def test_metric_attributes_accept_alexa_change_report_job_kind() -> None:
    assert bounded_metric_attributes({"job_kind": "alexa_change_report"}) == {
        "job_kind": "alexa_change_report"
    }


def test_metric_attributes_exclude_retired_worker_jobs_and_keep_ring_token_loop() -> None:
    assert (
        bounded_metric_attributes(
            {
                "job_kind": "check_in_due",
                "loop_name": "confirmation_expiry",
            }
        )
        == {}
    )
    assert bounded_metric_attributes(
        {
            "job_kind": "ring_link_lapsed",
            "loop_name": "ring_token_expiry",
        }
    ) == {
        "job_kind": "ring_link_lapsed",
        "loop_name": "ring_token_expiry",
    }


def test_production_telemetry_requires_otlp_destination() -> None:
    with pytest.raises(ValueError, match="SURESIGHT_OTLP_ENDPOINT is required"):
        validate_telemetry_configuration("production", None)

    validate_telemetry_configuration("development", None)
    validate_telemetry_configuration("production", "https://telemetry.example/v1")


def test_otlp_log_handler_redacts_messages_and_structured_fields() -> None:
    import logging

    from suresight_core.telemetry import RedactingOTelLoggingHandler

    class FakeLogger:
        def emit(self, **record: Any) -> None:
            captured_records.append(record)

    captured_records: list[dict[str, Any]] = []

    class FakeLoggerProvider:
        def get_logger(self, _name: str) -> object:
            return FakeLogger()

    handler = RedactingOTelLoggingHandler(FakeLoggerProvider())  # type: ignore[arg-type]
    source = logging.LogRecord(
        "suresight.test",
        logging.ERROR,
        __file__,
        1,
        "Bearer %s",
        ("very-secret-token",),
        None,
    )
    source.phone_number = "+1 206 555 0144"
    original_message = source.getMessage()
    handler.emit(source)

    assert source.getMessage() == original_message
    assert captured_records[0]["body"] == "[REDACTED]"
    assert captured_records[0]["attributes"]["phone_number"] == "[REDACTED]"


def test_otlp_log_handler_exports_redacted_exception_details() -> None:
    import logging
    import sys

    from suresight_core.telemetry import RedactingOTelLoggingHandler

    captured: list[dict[str, Any]] = []

    class FakeLogger:
        def emit(self, **record: Any) -> None:
            captured.append(record)

    class FakeLoggerProvider:
        def get_logger(self, _name: str) -> FakeLogger:
            return FakeLogger()

    handler = RedactingOTelLoggingHandler(FakeLoggerProvider())  # type: ignore[arg-type]
    try:
        raise RuntimeError("provider failed for person@example.com")
    except RuntimeError:
        record = logging.LogRecord(
            "suresight.worker", logging.ERROR, __file__, 1, "provider_failed", (), sys.exc_info()
        )
    handler.emit(record)

    exception = captured[0]["attributes"]["exception"]
    assert "RuntimeError: provider failed for [REDACTED]" in exception
    assert "person@example.com" not in exception


def test_otlp_log_handler_does_not_reexport_exporter_failures() -> None:
    import logging

    from suresight_core.telemetry import RedactingOTelLoggingHandler

    captured: list[dict[str, Any]] = []

    class FakeLogger:
        def emit(self, **record: Any) -> None:
            captured.append(record)

    class FakeLoggerProvider:
        def get_logger(self, _name: str) -> FakeLogger:
            return FakeLogger()

    handler = RedactingOTelLoggingHandler(FakeLoggerProvider())  # type: ignore[arg-type]
    record = logging.LogRecord(
        "opentelemetry.exporter.otlp.proto.http.log_exporter",
        logging.ERROR,
        __file__,
        1,
        "export failed",
        (),
        None,
    )
    handler.emit(record)

    assert captured == []


def test_otlp_log_handler_adds_searchable_request_and_trace_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import logging
    from types import SimpleNamespace

    from suresight_core.telemetry import RedactingOTelLoggingHandler

    captured: list[dict[str, Any]] = []

    class FakeLogger:
        def emit(self, **record: Any) -> None:
            captured.append(record)

    class FakeLoggerProvider:
        def get_logger(self, _name: str) -> FakeLogger:
            return FakeLogger()

    span_context = SimpleNamespace(
        is_valid=True,
        trace_id=int("1" * 32, 16),
        span_id=int("2" * 16, 16),
    )
    monkeypatch.setattr(
        telemetry.trace,
        "get_current_span",
        lambda: SimpleNamespace(get_span_context=lambda: span_context),
    )
    handler = RedactingOTelLoggingHandler(FakeLoggerProvider())  # type: ignore[arg-type]
    record = logging.LogRecord(
        "suresight.api", logging.ERROR, __file__, 1, "request failed", (), None
    )

    with bind_request_id("01ARZ3NDEKTSV4RRFFQ69G5FAV"):
        handler.emit(record)

    assert captured[0]["attributes"] == {
        "logger.name": "suresight.api",
        "request_id": "01ARZ3NDEKTSV4RRFFQ69G5FAV",
        "trace_id": "1" * 32,
        "span_id": "2" * 16,
    }


def test_otlp_signal_endpoints_cover_logs_metrics_and_traces() -> None:
    endpoint = "https://collector.example/otlp"

    assert telemetry.otlp_signal_endpoints(endpoint) == {
        "logs": "https://collector.example/otlp/v1/logs",
        "metrics": "https://collector.example/otlp/v1/metrics",
        "traces": "https://collector.example/otlp/v1/traces",
    }


def test_exporter_health_metric_reflects_each_signal() -> None:
    from opentelemetry.sdk.logs.export import LogRecordExporter, LogRecordExportResult

    class FakeExporter(LogRecordExporter):
        def export(self, batch: Any) -> LogRecordExportResult:
            del batch
            return LogRecordExportResult.SUCCESS

        def force_flush(self, timeout_millis: int = 30000) -> bool:
            del timeout_millis
            return True

        def shutdown(self, timeout_millis: float = 30000, **kwargs: Any) -> None:
            del timeout_millis, kwargs

    TrackingLogExporter(FakeExporter(), "logs").export([])
    observations = exporter_health_observations(telemetry.CallbackOptions())

    assert {
        item.attributes["signal"]: item.value
        for item in observations
        if item.attributes is not None
    } == {
        "logs": 1,
        "metrics": 0,
        "traces": 0,
    }
    assert exporter_health_snapshot()["logs"] == 1


def test_exporter_wrapper_records_success_and_failure() -> None:
    from opentelemetry.sdk.logs.export import LogRecordExporter, LogRecordExportResult

    class FakeExporter(LogRecordExporter):
        fail = False

        def export(self, batch: Any) -> LogRecordExportResult:
            del batch
            if self.fail:
                raise RuntimeError("collector unavailable")
            return LogRecordExportResult.SUCCESS

        def force_flush(self, timeout_millis: int = 30000) -> bool:
            del timeout_millis
            return True

        def shutdown(self, timeout_millis: float = 30000, **kwargs: Any) -> None:
            del timeout_millis, kwargs

    fake_exporter = FakeExporter()
    exporter = TrackingLogExporter(fake_exporter, "logs")
    exporter.export([])
    assert exporter_health_snapshot()["logs"] == 1
    fake_exporter.fail = True
    with pytest.raises(RuntimeError, match="collector unavailable"):
        exporter.export([])
    assert exporter_health_snapshot()["logs"] == 0


def test_psycopg_instrumentation_disables_parameter_capture(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from opentelemetry.instrumentation.psycopg import PsycopgInstrumentor

    calls: list[dict[str, Any]] = []

    def instrument(self: Any, **kwargs: Any) -> None:
        calls.append(kwargs)

    monkeypatch.setattr(PsycopgInstrumentor, "instrument", instrument)
    configure_psycopg_instrumentation(telemetry.trace.get_tracer_provider())  # type: ignore[arg-type]

    assert calls[0]["capture_parameters"] is False
    assert calls[0]["enable_commenter"] is False


def test_request_id_is_attached_to_database_child_spans() -> None:
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(RequestIdSpanProcessor())
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("test.database")
    request_id = "01ARZ3NDEKTSV4RRFFQ69G5FAV"

    with bind_request_id(request_id), tracer.start_as_current_span("db.query"):
        pass

    span = exporter.get_finished_spans()[0]
    assert span.attributes["request_id"] == request_id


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


def test_json_log_formatter_keeps_redacted_exception_details() -> None:
    import logging
    import sys

    try:
        raise RuntimeError("provider failed for person@example.com")
    except RuntimeError:
        record = logging.LogRecord(
            name="test.worker",
            level=logging.ERROR,
            pathname="worker.py",
            lineno=42,
            msg="worker_step_failed",
            args=(),
            exc_info=sys.exc_info(),
        )
    record.exception = "caller supplied text"

    payload = json.loads(JsonLogFormatter().format(record))

    assert "RuntimeError: provider failed for [REDACTED]" in payload["exception"]
    assert "person@example.com" not in payload["exception"]
    assert "Traceback (most recent call last)" in payload["exception"]


@pytest.mark.parametrize("invalid_exc_info", [False, (None, None, None)])
def test_json_log_formatter_ignores_empty_or_malformed_exception_info(
    invalid_exc_info: object,
) -> None:
    import logging

    record = logging.LogRecord("test", logging.ERROR, "test.py", 1, "failed", (), None)
    record.exc_info = invalid_exc_info  # type: ignore[assignment]

    payload = json.loads(JsonLogFormatter().format(record))

    assert "exception" not in payload
