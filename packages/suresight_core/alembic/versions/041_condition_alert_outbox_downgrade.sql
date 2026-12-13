DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM app.condition_alert_incidents) THEN
        RAISE EXCEPTION 'Cannot downgrade while condition alert incident history exists';
    END IF;
END;
$$;

DROP TABLE app.condition_alert_outbox;
DROP TABLE app.condition_alert_incidents;
ALTER TABLE app.homes DROP COLUMN package_wait_hours;

ALTER TABLE app.deliveries DROP CONSTRAINT deliveries_kind_check;
ALTER TABLE app.deliveries ADD CONSTRAINT deliveries_kind_check CHECK (kind IN (
    'check_in', 'emergency', 'watch', 'camera_check', 'nightly_sweep',
    'storm_check', 'message', 'confirmation', 'ring_link_lapsed'
));

ALTER TABLE app.worker_jobs DROP CONSTRAINT ck_worker_jobs_kind;
ALTER TABLE app.worker_jobs ADD CONSTRAINT ck_worker_jobs_kind CHECK (kind IN (
    'check_in_due', 'check_in_missed', 'emergency_wave', 'confirmation_resume',
    'camera_look', 'nightly_sweep', 'sweep_aggregate', 'storm_check', 'watch',
    'ring_webhook_followup', 'ring_link_lapsed', 'change_applied',
    'member_invitation', 'data_export', 'ring_account_unlink', 'change_expired',
    'change_confirmation', 'ring_integration_completion', 'slo_evaluation',
    'alexa_change_report', 'battery_solar_sample', 'package_watch', 'camera_event_check'
));
