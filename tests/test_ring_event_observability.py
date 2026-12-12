"""OpenSpec ring-event-ingestion: preserve bounded unknown-subtype observability."""

from datetime import UTC, datetime

import pytest
from services.worker.worker_metrics import WorkerMetrics

from ring_sandbox import RingVerificationTag, ring_behavior_suite
from suresight_core.ring.webhook_events import RingWebhookEvent
from suresight_core.ring.webhook_followups import observe_unknown_motion_subtype

pytestmark = ring_behavior_suite(RingVerificationTag.ASSUMED)


def test_unknown_motion_subtype_logs_exact_label_and_counts_without_label_cardinality(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Unknown provider labels are queryable without creating metric dimensions."""
    metrics = WorkerMetrics()
    event = RingWebhookEvent(
        event_type="motion_detected",
        ring_account_id="opaque-account",
        payload={"data": {"type": "motion_detected", "attributes": {"sub_type": "new/v2"}}},
        received_at=datetime(2026, 12, 12, tzinfo=UTC),
    )
    observe_unknown_motion_subtype(event, metrics.observe_unknown_ring_subtype)

    unknown_records = [
        record
        for record in caplog.records
        if record.getMessage() == "worker_ring_webhook_unknown_subtype"
    ]
    assert len(unknown_records) == 1
    assert unknown_records[0].__dict__.get("event_subtype") == "new/v2"
    assert metrics.snapshot()["ring_unknown_subtypes_total"] == 1
    assert "ring_unknown_subtype_labels" not in metrics.snapshot()
