"""Contract checks for production OTLP exporter alerting."""

from __future__ import annotations

from pathlib import Path

import yaml

ALERT_PATH = (
    Path(__file__).parents[1]
    / "ops"
    / "grafana"
    / "alerts"
    / "telemetry-exporter-unhealthy.yaml"
)


def test_exporter_alert_covers_health_zero_and_total_metric_loss() -> None:
    with ALERT_PATH.open(encoding="utf-8") as alert_file:
        alert = yaml.safe_load(alert_file)

    spec = alert["spec"]
    assert spec["for"] == "5m"
    assert spec["noDataState"] == "Alerting"
    assert spec["execErrState"] == "Alerting"
    assert "min by (service_name, signal)" in spec["expressions"]["A"]["model"]["expr"]
    assert "suresight_telemetry_exporter_healthy" in spec["expressions"]["A"]["model"]["expr"]
