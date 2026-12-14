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

## API database connection capacity

The API database call sites currently use direct Postgres connections and close
them after each operation; no shared API connection pool is configured. API
request-duration metrics, 5xx alerts, Postgres spans, and Ring webhook
persistence error logs provide partial visibility, but they do not report API
connection count, connection setup time, or threadpool saturation. Do not treat
the existing API 5xx alert as an early connection-capacity alert.

Before increasing production traffic, configure a database-provider metric or
dashboard for active client connections and the provider's connection limit.
Show connection headroom alongside API request rate, request latency, 5xx
rate, and Postgres spans filtered to `service.name="api"`. If the provider
cannot distinguish API connections from other services, reserve the known
worker, MCP, migration, and operator capacity before calculating API headroom.

Set the connection warning threshold from the deployment's connection budget:
subtract reserved non-API connections from the database connection limit,
then alert when API use reaches the configured warning fraction for five
minutes. Keep the threshold in deployment configuration; do not copy a limit
from another database plan. Provider-level active connections and API 5xx are
the available signals until the API exports connection-specific metrics.

When a shared API pool is introduced, export bounded metrics for active
connections, waiting requests, pool-wait duration, connection failures, and
pool saturation. Label them by service and pool role only. Do not add request,
account, home, device, or provider-payload labels. Keep the connection budget
and warning threshold in the runbook with each deployment's replica and worker
counts.
