DELETE FROM app.worker_jobs WHERE kind = 'alexa_change_report';
DELETE FROM app.home_consents WHERE purpose = 'virtual_sensors';

DROP TABLE app.alexa_virtual_sensors;
DROP TABLE app.alexa_smart_home_links;

ALTER TABLE app.homes
    DROP COLUMN anything_counts_enabled,
    DROP COLUMN virtual_sensor_checkin_enabled;

ALTER TABLE app.worker_jobs DROP CONSTRAINT ck_worker_jobs_kind;
ALTER TABLE app.worker_jobs ADD CONSTRAINT ck_worker_jobs_kind
    CHECK (kind IN (
        'check_in_due', 'check_in_missed', 'emergency_wave', 'confirmation_resume',
        'camera_look', 'nightly_sweep', 'sweep_aggregate', 'storm_check', 'watch',
        'ring_webhook_followup', 'ring_link_lapsed', 'change_applied',
        'member_invitation', 'data_export', 'ring_account_unlink', 'change_expired',
        'change_confirmation', 'ring_integration_completion', 'slo_evaluation'
    ));

ALTER TABLE app.home_consents DROP CONSTRAINT ck_home_consents_purpose;
ALTER TABLE app.home_consents ADD CONSTRAINT home_consents_purpose_check
    CHECK (purpose IN ('check_ins', 'look_in'));
