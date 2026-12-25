"""Bounded OpenTelemetry setup, request correlation, and redacted JSON logging."""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from logging import LogRecord
from time import perf_counter
from types import TracebackType
from typing import Any, cast

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from opentelemetry import context, metrics, propagate, trace
from opentelemetry.context import Context
from opentelemetry.exporter.otlp.proto.http.log_exporter import OTLPLogExporter
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.logs import SeverityNumber, set_logger_provider
from opentelemetry.metrics import (
    CallbackOptions,
    Counter,
    Histogram,
    ObservableGauge,
    Observation,
)
from opentelemetry.sdk.logs import LoggerProvider
from opentelemetry.sdk.logs.export import BatchLogRecordProcessor, LogRecordExporter
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import MetricExporter, PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter
from opentelemetry.trace import Link, Span, SpanContext, SpanKind, TraceFlags, TraceState
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from suresight_core.domain.errors import ERROR_DISPOSITIONS
from suresight_core.jobs.ids import new_ulid, require_ulid
from suresight_core.jobs.trace_context import parse_traceparent
from suresight_core.redaction import redact_sensitive_data

_REQUEST_ID: ContextVar[str | None] = ContextVar("suresight_request_id", default=None)
_LOG_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})
_SDK_LOCK = threading.Lock()
_sdk_endpoint: str | None = None
_logger_provider: LoggerProvider | None = None
_EXPORTER_STATE = {"logs": 0, "metrics": 0, "traces": 0}
_STANDARD_LOG_RECORD_FIELDS = frozenset(logging.LogRecord("", 0, "", 0, "", (), None).__dict__)
_METRIC_VALUE_ALLOWLIST: dict[str, frozenset[str]] = {
    "service_name": frozenset({"api", "mcp", "agent", "worker"}),
    "http_request_method": frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"}),
    "http_response_status_code": frozenset(
        {
            "200",
            "201",
            "202",
            "204",
            "301",
            "302",
            "400",
            "401",
            "403",
            "404",
            "409",
            "422",
            "429",
            "500",
            "502",
            "503",
        }
    ),
    "tool_name": frozenset(
        {
            "change",
            "home_read",
            "message_send",
            "camera_check",
            "media_get",
            "unknown",
        }
    ),
    "role": frozenset({"holder", "system_agent"}),
    "delivery_channel": frozenset({"text", "push", "email", "alexa"}),
    "delivery_status": frozenset({"sent", "failed", "sending", "deferred"}),
    "loop_name": frozenset(
        {
            "ring_token_expiry",
            "job_loop",
            "reconciler_loop",
            "ring_webhook_followups",
            "ring_integration_completions",
        }
    ),
    "job_kind": frozenset(
        {
            "ring_link_lapsed",
            "nightly_sweep",
            "sweep_aggregate",
            "storm_check",
            "watch",
            "camera_look",
            "alexa_change_report",
        }
    ),
    "result": frozenset({"success", "error", "failure", "degraded", "dead", "queued"}),
    "error_code": frozenset(ERROR_DISPOSITIONS),
}


class JsonLogFormatter(logging.Formatter):
    """Emit compact JSON while redacting every structured and message value."""

    def format(self, record: LogRecord) -> str:
        span_context = trace.get_current_span().get_span_context()
        request_id = getattr(record, "request_id", None) or _REQUEST_ID.get()
        event: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "request_id": request_id,
            "trace_id": f"{span_context.trace_id:032x}" if span_context.is_valid else None,
            "span_id": f"{span_context.span_id:016x}" if span_context.is_valid else None,
            "latency_ms": getattr(record, "latency_ms", None),
        }
        for field_name, value in record.__dict__.items():
            if field_name not in _STANDARD_LOG_RECORD_FIELDS and not field_name.startswith("_"):
                event[field_name] = value
        exception_text = _format_exception_info(record.exc_info)
        if exception_text is not None:
            event["exception"] = exception_text
        return json.dumps(redact_sensitive_data(event), separators=(",", ":"), default=str)


class RequestCorrelationMiddleware:
    """Validate or create a ULID and trace each inbound HTTP request."""

    def __init__(
        self,
        app: ASGIApp,
        service_name: str,
        request_counter: Counter,
        request_duration: Histogram,
    ) -> None:
        self._app = app
        self._service_name = service_name
        self._tracer = trace.get_tracer(f"suresight.{service_name}")
        self._request_counter = request_counter
        self._request_duration = request_duration

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        selected_id = new_ulid()
        headers = {
            key.decode("latin-1").lower(): value.decode("latin-1")
            for key, value in scope.get("headers", [])
        }
        received_id = headers.get("x-request-id")
        if received_id is not None:
            try:
                selected_id = require_ulid(received_id)
            except ValueError:
                response = JSONResponse(
                    status_code=400,
                    content={
                        "code": "VALIDATION",
                        "detail": "X-Request-ID must be a ULID",
                        "request_id": selected_id,
                    },
                )
                response.headers["X-Request-ID"] = selected_id
                await response(scope, receive, send)
                return

        scope.setdefault("state", {})["request_id"] = selected_id
        extracted = TraceContextTextMapPropagator().extract(headers)
        context_token = context.attach(extracted)
        request_token = _REQUEST_ID.set(selected_id)
        started_at = perf_counter()
        response_status = 500
        try:
            with self._tracer.start_as_current_span(
                f"{self._service_name}.http.request", kind=SpanKind.SERVER
            ) as span:
                span.set_attribute("request_id", selected_id)
                span.set_attribute("service.name", self._service_name)
                span.set_attribute("http.request.method", scope.get("method", ""))

                async def send_response(message: Message) -> None:
                    if message["type"] == "http.response.start":
                        route = scope.get("route")
                        route_path = getattr(route, "path", None)
                        if isinstance(route_path, str):
                            span.set_attribute("http.route", route_path)
                        response_headers = [
                            (key, value)
                            for key, value in message.get("headers", [])
                            if key.lower() != b"x-request-id"
                        ]
                        response_headers.append((b"x-request-id", selected_id.encode("ascii")))
                        message = {**message, "headers": response_headers}
                        status_code = message.get("status", 500)
                        if isinstance(status_code, int):
                            nonlocal response_status
                            response_status = status_code
                            span.set_attribute("http.response.status_code", status_code)
                            if status_code >= 500:
                                span.set_status(trace.Status(trace.StatusCode.ERROR))
                    await send(message)

                try:
                    await self._app(scope, receive, send_response)
                except Exception as error:
                    record_redacted_exception(span, error)
                    span.set_status(trace.Status(trace.StatusCode.ERROR))
                    raise
        finally:
            attributes = bounded_metric_attributes(
                {
                    "service_name": self._service_name,
                    "http_request_method": scope.get("method", ""),
                    "http_response_status_code": str(response_status),
                }
            )
            elapsed = perf_counter() - started_at
            self._request_counter.add(1, attributes)
            self._request_duration.record(elapsed, attributes)
            _REQUEST_ID.reset(request_token)
            context.detach(context_token)


def configure_service_telemetry(
    app: FastAPI,
    service_name: str,
    endpoint: str | None,
    headers: str | None,
    log_level: str = "INFO",
) -> None:
    """Configure bounded OTLP exporters and add request correlation."""
    _configure_sdk(service_name, endpoint, headers)
    _configure_log_output(log_level)
    meter = metrics.get_meter(f"suresight.{service_name}")
    app.add_middleware(
        RequestCorrelationMiddleware,
        service_name=service_name,
        request_counter=meter.create_counter("http_server_requests_total"),
        request_duration=meter.create_histogram("http_server_request_duration_seconds", unit="s"),
    )


def _configure_sdk(service_name: str, endpoint: str | None, headers: str | None) -> None:
    global _logger_provider, _sdk_endpoint
    if endpoint is None or not endpoint.strip():
        return
    if not endpoint.startswith(("http://", "https://")):
        raise ValueError("OTLP endpoint must be an HTTP or HTTPS URL")
    selected_headers = _parse_headers(headers)
    with _SDK_LOCK:
        if _sdk_endpoint is not None:
            if endpoint != _sdk_endpoint:
                raise RuntimeError("OTLP endpoint changed after telemetry initialization")
            return
        resource = Resource.create({"service.name": service_name})
        signal_endpoints = otlp_signal_endpoints(endpoint)
        tracer_provider = TracerProvider(resource=resource)
        tracer_provider.add_span_processor(RequestIdSpanProcessor())
        span_exporter = OTLPSpanExporter(
            endpoint=signal_endpoints["traces"],
            headers=selected_headers,
            timeout=3,
        )
        span_exporter = _TrackingSpanExporter(span_exporter, "traces")
        tracer_provider.add_span_processor(
            BatchSpanProcessor(
                span_exporter,
                max_queue_size=512,
                max_export_batch_size=128,
                schedule_delay_millis=5000,
                export_timeout_millis=3000,
            )
        )
        metric_exporter = OTLPMetricExporter(
            endpoint=signal_endpoints["metrics"],
            headers=selected_headers,
            timeout=3,
        )
        metric_exporter = _TrackingMetricExporter(metric_exporter, "metrics")
        metric_reader = PeriodicExportingMetricReader(
            metric_exporter,
            export_interval_millis=10000,
            export_timeout_millis=3000,
        )
        log_exporter = OTLPLogExporter(
            endpoint=signal_endpoints["logs"],
            headers=selected_headers,
            timeout=3,
        )
        log_exporter = TrackingLogExporter(log_exporter, "logs")
        logger_provider = LoggerProvider(resource=resource)
        logger_provider.add_log_record_processor(
            BatchLogRecordProcessor(
                log_exporter,
                max_queue_size=512,
                max_export_batch_size=128,
                schedule_delay_millis=5000,
                export_timeout_millis=3000,
            )
        )
        trace.set_tracer_provider(tracer_provider)
        metrics.set_meter_provider(MeterProvider(resource=resource, metric_readers=[metric_reader]))
        set_logger_provider(logger_provider)
        meter = metrics.get_meter(f"suresight.{service_name}")
        meter.create_observable_gauge(
            "suresight_telemetry_exporter_healthy",
            callbacks=[exporter_health_observations],
            description="Whether the most recent export succeeded for each OTLP signal.",
        )
        configure_psycopg_instrumentation(tracer_provider)
        _logger_provider = logger_provider
        _sdk_endpoint = endpoint


def _configure_log_output(log_level: str) -> None:
    if log_level not in _LOG_LEVELS:
        raise ValueError("SURESIGHT_LOG_LEVEL must be DEBUG, INFO, WARNING, ERROR, or CRITICAL")
    level = logging.getLevelNamesMapping()[log_level]
    logging.getLogger().setLevel(level)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    root = logging.getLogger()
    if not any(isinstance(selected, logging.StreamHandler) for selected in root.handlers):
        root.addHandler(logging.StreamHandler())
    for selected in root.handlers:
        if isinstance(selected, logging.StreamHandler):
            selected.setFormatter(JsonLogFormatter())
    if _logger_provider is not None and not any(
        isinstance(selected, RedactingOTelLoggingHandler) for selected in root.handlers
    ):
        root.addHandler(RedactingOTelLoggingHandler(_logger_provider))


class RedactingOTelLoggingHandler(logging.Handler):
    """Export a sanitized copy of each structured log record through OTLP."""

    def __init__(self, logger_provider: LoggerProvider) -> None:
        super().__init__(level=logging.NOTSET)
        self._logger = logger_provider.get_logger("suresight")

    def emit(self, record: LogRecord) -> None:
        if record.name.startswith(("opentelemetry.exporter.otlp", "opentelemetry.sdk.logs")):
            return
        safe_record = logging.makeLogRecord(record.__dict__.copy())
        exception_text = _format_exception_info(record.exc_info)
        safe_record.msg = redact_sensitive_data(record.getMessage())
        safe_record.args = ()
        safe_record.exc_info = None
        safe_record.exc_text = None
        safe_record.stack_info = None
        attributes: dict[str, Any] = {"logger.name": record.name}
        for field_name, value in tuple(safe_record.__dict__.items()):
            if field_name not in _STANDARD_LOG_RECORD_FIELDS and not field_name.startswith("_"):
                attributes[field_name] = redact_sensitive_data(value)
        if exception_text is not None:
            attributes["exception"] = redact_sensitive_data(exception_text)
        request_id = attributes.get("request_id") or _REQUEST_ID.get()
        if request_id is not None:
            attributes["request_id"] = request_id
        span_context = trace.get_current_span().get_span_context()
        if span_context.is_valid:
            attributes["trace_id"] = f"{span_context.trace_id:032x}"
            attributes["span_id"] = f"{span_context.span_id:016x}"
        severity_name = {logging.WARNING: "WARN", logging.CRITICAL: "FATAL"}.get(
            record.levelno, record.levelname
        )
        severity = getattr(SeverityNumber, severity_name, SeverityNumber.UNSPECIFIED)
        self._logger.emit(
            body=safe_record.getMessage(),
            severity_number=severity,
            severity_text=record.levelname,
            attributes=attributes,
        )


def _format_exception_info(exc_info: object) -> str | None:
    """Format only a complete exception triple, tolerating malformed log records."""
    if not isinstance(exc_info, tuple):
        return None
    exception_info = cast(tuple[object, ...], exc_info)
    if len(exception_info) != 3:
        return None
    exception_type, exception_value, traceback = exception_info
    if (
        not isinstance(exception_type, type)
        or not issubclass(exception_type, BaseException)
        or not isinstance(exception_value, BaseException)
        or (traceback is not None and not isinstance(traceback, TracebackType))
    ):
        return None
    formatted_info = cast(tuple[type[BaseException], BaseException, TracebackType | None], exc_info)
    return logging.Formatter().formatException(formatted_info)


def validate_telemetry_configuration(app_env: str, endpoint: str | None) -> None:
    """Require a central OTLP destination for staging and production services."""
    if app_env in {"staging", "production"} and (endpoint is None or not endpoint.strip()):
        raise ValueError(
            "SURESIGHT_OTLP_ENDPOINT is required when APP_ENV is staging or production"
        )


def configure_psycopg_instrumentation(tracer_provider: TracerProvider) -> None:
    """Trace psycopg operations without SQL parameters or injected SQL comments."""
    from opentelemetry.instrumentation.psycopg import PsycopgInstrumentor

    PsycopgInstrumentor().instrument(
        tracer_provider=tracer_provider,
        capture_parameters=False,
        enable_commenter=False,
    )


def exporter_health_observations(options: CallbackOptions) -> Sequence[Observation]:
    del options
    return [Observation(value, {"signal": signal}) for signal, value in _EXPORTER_STATE.items()]


def exporter_health_snapshot() -> dict[str, int]:
    """Return fixed-signal success state for health routes and contract tests."""
    return _EXPORTER_STATE.copy()


class RequestIdSpanProcessor(SpanProcessor):
    """Attach the bounded, validated request ID to every child span in context."""

    def on_start(self, span: Span, parent_context: Context | None = None) -> None:
        del parent_context
        request_id = _REQUEST_ID.get()
        if request_id is not None:
            span.set_attribute("request_id", request_id)


class _TrackingSpanExporter(SpanExporter):
    def __init__(self, exporter: SpanExporter, signal: str) -> None:
        super().__init__()
        self._exporter = exporter
        self._signal = signal

    def export(self, spans: Sequence[Any]) -> Any:
        try:
            result = self._exporter.export(spans)
        except Exception:
            _EXPORTER_STATE[self._signal] = 0
            raise
        _EXPORTER_STATE[self._signal] = int(result.name == "SUCCESS")
        return result

    def shutdown(self) -> None:
        self._exporter.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self._exporter.force_flush(timeout_millis)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._exporter, name)


class _TrackingMetricExporter(MetricExporter):
    def __init__(self, exporter: MetricExporter, signal: str) -> None:
        super().__init__(
            preferred_temporality=cast(Any, exporter)._preferred_temporality,
            preferred_aggregation=cast(Any, exporter)._preferred_aggregation,
        )
        self._exporter = exporter
        self._signal = signal

    def export(self, metrics_data: Any, timeout_millis: float = 10000, **kwargs: Any) -> Any:
        try:
            result = cast(Any, self._exporter).export(metrics_data, timeout_millis, **kwargs)
        except Exception:
            _EXPORTER_STATE[self._signal] = 0
            raise
        _EXPORTER_STATE[self._signal] = int(result.name == "SUCCESS")
        return result

    def shutdown(self, timeout_millis: float = 30000, **kwargs: Any) -> None:
        cast(Any, self._exporter).shutdown(timeout_millis, **kwargs)

    def force_flush(self, timeout_millis: float = 30000) -> bool:
        return self._exporter.force_flush(timeout_millis)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._exporter, name)


class TrackingLogExporter(LogRecordExporter):
    def __init__(self, exporter: LogRecordExporter, signal: str) -> None:
        super().__init__()
        self._exporter = exporter
        self._signal = signal

    def export(self, batch: Sequence[Any]) -> Any:
        try:
            result = self._exporter.export(batch)
        except Exception:
            _EXPORTER_STATE[self._signal] = 0
            raise
        _EXPORTER_STATE[self._signal] = int(result.name == "SUCCESS")
        return result

    def shutdown(self, timeout_millis: float = 30000, **kwargs: Any) -> None:
        self._exporter.shutdown(timeout_millis=timeout_millis, **kwargs)

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self._exporter.force_flush(timeout_millis)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._exporter, name)

    @property
    def wrapped_exporter(self) -> LogRecordExporter:
        return self._exporter


def _parse_headers(value: str | None) -> dict[str, str]:
    if value is None:
        return {}
    parsed: dict[str, str] = {}
    for item in value.split(","):
        key, separator, header_value = item.strip().partition("=")
        if not separator or not key or not header_value:
            raise ValueError("OTLP headers must be comma-separated key=value pairs")
        parsed[key] = header_value
    return parsed


def _signal_endpoint(endpoint: str, signal: str) -> str:
    path = f"/v1/{signal}"
    return endpoint if endpoint.endswith(path) else endpoint.rstrip("/") + path


def otlp_signal_endpoints(endpoint: str) -> dict[str, str]:
    """Return the OTLP HTTP destination used by every configured signal."""
    return {signal: _signal_endpoint(endpoint, signal) for signal in ("logs", "metrics", "traces")}


def current_request_id() -> str | None:
    """Return the request correlation ID bound to this execution context."""
    return _REQUEST_ID.get()


def record_redacted_exception(span: Span, error: Exception) -> None:
    """Record exception diagnostics without exporting raw sensitive values."""
    span.add_event(
        "exception",
        {
            "exception.type": type(error).__name__,
            "exception.message": redact_sensitive_data(str(error)),
        },
    )


@contextmanager
def bind_request_id(request_id: str) -> Generator[None, None, None]:
    """Bind a validated correlation ID to a worker or agent execution context."""
    selected_id = require_ulid(request_id)
    token = _REQUEST_ID.set(selected_id)
    try:
        yield
    finally:
        _REQUEST_ID.reset(token)


def current_trace_id() -> str | None:
    """Return the current valid trace ID in hexadecimal form."""
    span_context = trace.get_current_span().get_span_context()
    return f"{span_context.trace_id:032x}" if span_context.is_valid else None


@contextmanager
def client_span(operation: str) -> Generator[Span, None, None]:
    """Record an external HTTP client operation without adding trace headers."""
    with trace.get_tracer("suresight.external_clients").start_as_current_span(
        operation,
        kind=SpanKind.CLIENT,
    ) as span:
        try:
            yield span
        except Exception as error:
            record_redacted_exception(span, error)
            span.set_status(trace.Status(trace.StatusCode.ERROR))
            raise


@contextmanager
def traced_span(
    operation: str,
    *,
    instrumentation_name: str,
) -> Generator[Span, None, None]:
    """Record one internal operation and redact exception events."""
    with trace.get_tracer(instrumentation_name).start_as_current_span(operation) as span:
        try:
            yield span
        except Exception as error:
            record_redacted_exception(span, error)
            span.set_status(trace.Status(trace.StatusCode.ERROR))
            raise


def current_traceparent() -> str | None:
    """Serialize the current valid span context as a W3C traceparent."""
    carrier: dict[str, str] = {}
    propagate.inject(carrier)
    value = carrier.get("traceparent")
    if value is None:
        return None
    try:
        parse_traceparent(value)
    except ValueError:
        return None
    return value


def internal_trace_headers() -> dict[str, str]:
    """Return trace and request headers for trusted internal HTTP hops."""
    carrier: dict[str, str] = {}
    propagate.inject(carrier)
    request_id = current_request_id()
    if request_id is not None:
        carrier["X-Request-ID"] = request_id
    return carrier


def trace_context_for_parent(traceparent: str | None) -> Context | None:
    """Extract a valid persisted parent context, returning None for a root span."""
    if traceparent is None:
        return None
    try:
        parse_traceparent(traceparent)
    except ValueError as error:
        raise ValueError("persisted traceparent is invalid") from error
    extracted = TraceContextTextMapPropagator().extract({"traceparent": traceparent})
    span_context = trace.get_current_span(extracted).get_span_context()
    return extracted if span_context.is_valid else None


def span_link_for_traceparent(traceparent: str | None) -> Link | None:
    """Create a Span Link for a valid delayed-job parent trace context."""
    if traceparent is None:
        return None
    try:
        trace_id, span_id, flags = parse_traceparent(traceparent)
    except ValueError as error:
        raise ValueError("persisted traceparent is invalid") from error
    return Link(
        SpanContext(
            trace_id=trace_id,
            span_id=span_id,
            is_remote=True,
            trace_flags=TraceFlags(flags),
            trace_state=TraceState(),
        )
    )


@contextmanager
def worker_job_span(
    request_id: str,
    traceparent: str | None,
    *,
    delayed: bool,
    operation: str,
    job_kind: str,
) -> Generator[Span, None, None]:
    """Start a worker span, linking delayed work and parenting immediate work."""
    parent_context = None if delayed else trace_context_for_parent(traceparent)
    parent_link = span_link_for_traceparent(traceparent) if delayed else None
    links = [] if parent_link is None else [parent_link]
    with (
        bind_request_id(request_id),
        trace.get_tracer("suresight.worker").start_as_current_span(
            operation,
            context=parent_context,
            links=links,
        ) as span,
    ):
        span.set_attribute("request_id", request_id)
        span.set_attribute("job.kind", job_kind)
        yield span


def bounded_metric_attributes(attributes: dict[str, object]) -> dict[str, str]:
    """Keep only allowed metric labels with values drawn from low-cardinality sets."""
    selected: dict[str, str] = {}
    for name, value in attributes.items():
        values = _METRIC_VALUE_ALLOWLIST.get(name)
        if values is None or not isinstance(value, str) or value not in values:
            continue
        selected[name] = value
    return selected


def create_counter(name: str, unit: str = "1") -> Counter:
    """Create a service-wide counter using the configured SDK or local no-op meter."""
    return metrics.get_meter("suresight").create_counter(name, unit=unit)


def create_histogram(name: str, unit: str) -> Histogram:
    """Create a service-wide histogram using the configured SDK or local no-op meter."""
    return metrics.get_meter("suresight").create_histogram(name, unit=unit)


def create_observable_gauge(
    name: str,
    callback: Callable[[CallbackOptions], Sequence[Observation]],
    unit: str = "1",
) -> ObservableGauge:
    """Create an observable gauge using the configured or local no-op meter."""
    return metrics.get_meter("suresight").create_observable_gauge(
        name,
        callbacks=[callback],
        unit=unit,
    )
