# SureSight Grafana alerts

These files are Grafana Unified Alerting `rules.alerting.grafana.app/v1beta1`
`AlertRule` resources. Grafana Cloud does not support provisioning alerting
resources from local provisioning files; apply each manifest through the
Grafana Alert Rules API at
`/apis/rules.alerting.grafana.app/v1beta1/namespaces/{namespace}/alertrules`.
The namespace, folder UID, and Prometheus-compatible data source UID are
specific to the Grafana stack. Set `metadata.annotations["grafana.app/folder"]`
and every query's `datasourceUID` to the values for that stack before applying.

Rules without an `action` label use direct routing to the Grafana contact
point named `suresight-ops-email`. Configure that contact point as an email
integration in Grafana; the destination address is managed in Grafana and is
not stored in this repository.

Rules labeled `action=page` or `action=ticket` omit per-rule
`notificationSettings` so Grafana notification policies can route them by
label. Configure policy matchers for `action=page` and `action=ticket` in the
Grafana stack, and connect each policy to its intended paging or ticketing
contact point. Those policies and destination integrations are external to
these rule manifests; until configured and exercised in the target stack,
page-versus-ticket delivery is not certified.

## Metric and probe contract

- Worker supervision exports
  `suresight_worker_loop_heartbeat_timestamp_seconds{loop_name}` as the Unix
  time of each loop's most recent heartbeat.
- The confirmation expiry sweep exports
  `suresight_confirmation_expiry_last_success_timestamp_seconds` as the Unix
  time of its latest successful sweep.
- Ring refresh failures increment
  `suresight_ring_token_refresh_failures_total`.
- The worker reconciler exports
  `suresight_worker_queued_critical_job_age_seconds{job_kind}` for bounded
  safety-critical job kinds; `suresight_worker_undelivered_expected_check_ins`
  for expected daily check-ins without any sent prompt after ten minutes;
  `suresight_worker_dead_jobs{urgency="critical|ticket"}` for retained dead
  jobs; and `suresight_worker_overdue_emergency_first_contacts` for emergencies
  without a first sent contact within sixty seconds.
- API request duration counts use
  `http_server_request_duration_seconds_count` with bounded `service_name`,
  `http_request_method`, and `http_response_status_code` labels. Request paths
  are excluded to keep metric cardinality bounded.
- OTLP exporter health uses
  `suresight_telemetry_exporter_healthy{service_name,signal}`. The
  `telemetry-exporter-unhealthy` rule pages when any reported signal stays
  unhealthy for five minutes and treats total metric loss as an alert.
- A blackbox HTTP synthetic probe exports `probe_success` with
  `job="suresight-synthetic"` and `probe="api_readyz"` for `GET /readyz`.
- A blackbox HTTP synthetic probe exports `probe_http_status_code` with
  `job="suresight-synthetic"` and `probe="api_unauthenticated_link"` for an
  unauthenticated `POST /link`. Its only accepted statuses are 401 and 302;
  200, 500, and other statuses alert. The probe must omit session cookies and
  authorization headers.

Page-level alert rules set `noDataState: Alerting`, so missing telemetry or
synthetic probe data also alerts through the configured contact point. The
routine dead-job ticket rule uses `noDataState: OK` to avoid opening tickets
when its gauge is absent.
