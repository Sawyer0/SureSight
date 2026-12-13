ALTER TABLE app.worker_jobs DROP CONSTRAINT ck_worker_jobs_kind;
ALTER TABLE app.worker_jobs ADD CONSTRAINT ck_worker_jobs_kind CHECK (kind IN (
    'check_in_due', 'check_in_missed', 'emergency_wave', 'confirmation_resume',
    'camera_look', 'nightly_sweep', 'sweep_aggregate', 'storm_check', 'watch',
    'ring_webhook_followup', 'ring_link_lapsed', 'change_applied',
    'member_invitation', 'data_export', 'ring_account_unlink', 'change_expired',
    'change_confirmation', 'ring_integration_completion', 'slo_evaluation',
    'alexa_change_report', 'battery_solar_sample', 'package_watch', 'camera_event_check',
    'condition_alert_delivery'
));

ALTER TABLE app.deliveries DROP CONSTRAINT deliveries_kind_check;
ALTER TABLE app.deliveries ADD CONSTRAINT deliveries_kind_check CHECK (kind IN (
    'check_in', 'emergency', 'watch', 'camera_check', 'nightly_sweep',
    'storm_check', 'message', 'confirmation', 'ring_link_lapsed', 'condition_alert'
));

ALTER TABLE app.homes
    ADD COLUMN package_wait_hours SMALLINT NOT NULL DEFAULT 3
        CHECK (package_wait_hours BETWEEN 1 AND 24);

CREATE TABLE app.condition_alert_incidents (
    id UUID PRIMARY KEY,
    home_id UUID NOT NULL REFERENCES app.homes(id) ON DELETE CASCADE,
    device_id UUID NOT NULL REFERENCES app.devices(id) ON DELETE CASCADE,
    condition TEXT NOT NULL CHECK (condition IN (
        'camera_offline', 'camera_needs_light', 'camera_view_blocked', 'package_waiting'
    )),
    status TEXT NOT NULL CHECK (status IN ('open', 'resolved')),
    opened_at TIMESTAMPTZ NOT NULL,
    resolved_at TIMESTAMPTZ,
    resolution_body TEXT,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    CHECK ((status = 'open' AND resolved_at IS NULL AND resolution_body IS NULL) OR
           (status = 'resolved' AND resolved_at IS NOT NULL AND resolution_body IS NOT NULL))
);

CREATE UNIQUE INDEX uq_condition_alert_one_open
    ON app.condition_alert_incidents (home_id, device_id, condition)
    WHERE status = 'open';
CREATE INDEX idx_condition_alert_home_open
    ON app.condition_alert_incidents (home_id, opened_at DESC);

CREATE TABLE app.condition_alert_outbox (
    id UUID PRIMARY KEY,
    incident_id UUID NOT NULL REFERENCES app.condition_alert_incidents(id) ON DELETE CASCADE,
    transition TEXT NOT NULL CHECK (transition IN ('opened', 'recovered', 'reminder')),
    request_id TEXT NOT NULL UNIQUE,
    body TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'sending', 'sent', 'failed', 'deferred', 'suppressed')),
    reminder_date DATE,
    delivery_channel TEXT CHECK (delivery_channel IN ('push', 'email')),
    error_code TEXT,
    due_at TIMESTAMPTZ NOT NULL,
    sent_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    CHECK ((transition = 'reminder' AND reminder_date IS NOT NULL) OR
           (transition <> 'reminder' AND reminder_date IS NULL))
);

CREATE UNIQUE INDEX uq_condition_alert_open_transition
    ON app.condition_alert_outbox (incident_id, transition)
    WHERE transition IN ('opened', 'recovered');
CREATE UNIQUE INDEX uq_condition_alert_reminder_day
    ON app.condition_alert_outbox (incident_id, reminder_date)
    WHERE transition = 'reminder';

GRANT SELECT, INSERT, UPDATE, DELETE ON app.condition_alert_incidents TO suresight_rw;
GRANT SELECT, INSERT, UPDATE, DELETE ON app.condition_alert_outbox TO suresight_rw;
GRANT SELECT ON app.condition_alert_incidents, app.condition_alert_outbox TO suresight_ro;
