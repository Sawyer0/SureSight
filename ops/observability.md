# Production telemetry operations

## Backend setup

Set `APP_ENV=production` and provide `SURESIGHT_OTLP_ENDPOINT` to every API,
MCP, agent, and worker deployment. The endpoint must be an HTTP or HTTPS OTLP
HTTP collector base URL. Set `SURESIGHT_OTLP_HEADERS` only when the collector
requires authentication; keep its value in the deployment secret store. Startup
fails configuration validation when a staging or production service has no
destination. Export queues and network calls are bounded, and telemetry export
does not gate application request handling.

The collector must accept OTLP HTTP signals at `/v1/traces`, `/v1/metrics`, and
`/v1/logs`. Index the resource field `service.name`, the log fields
`time_unix_nano`, `severity_text`, `logger.name`, and `body`, plus structured
`request_id`, `trace_id`, `span_id`, and `latency_ms` attributes. Use
`request_id` to find a request log and `trace_id` to open the complete trace.
The request and trace identifiers are also attached to child Postgres and
LangGraph checkpoint spans. SQL parameter capture and SQL commenter injection
are disabled.

Logs are JSON on stdout and are exported to OTLP. The exporter receives a
sanitized copy: sensitive message text and structured values are redacted, and
raw traceback and stack fields are not forwarded. Do not add credentials,
contact details, camera frames, or provider payloads to telemetry fields.

## Health and outage response

Watch `suresight_telemetry_exporter_healthy` by its fixed `signal` dimension
(`logs`, `metrics`, `traces`). A value of `1` means the last export succeeded;
`0` means the most recent export failed or has not succeeded yet. Alert on a
sustained zero for any signal and check the service's collector connectivity,
collector health, TLS trust, and secret configuration. The exporter metric is
sent through the same telemetry pipeline, so a complete collector outage can
delay central visibility; use service health and deployment logs while
recovering the collector.

Do not disable application authentication, Postgres account caps, callback
signature checks, or other safety-critical controls to recover telemetry. Once
the collector is healthy, verify all three signal gauges recover and query a
known request ID through its searchable log event and full trace.

## Async session verification

The API verifies browser session cookies with its synchronous Postgres driver
inside a worker thread. A slow database lookup can delay that request, while
unrelated async requests continue to run. Invalid or expired cookies remain
unauthenticated; database connection errors still fail the request and should
be investigated through API health and error telemetry.
