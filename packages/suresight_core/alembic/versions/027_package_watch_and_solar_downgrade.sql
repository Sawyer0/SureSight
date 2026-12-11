DELETE FROM app.worker_jobs
WHERE kind IN ('battery_solar_sample', 'package_watch');

DROP TABLE app.device_solar_daily_nets;
DROP TABLE app.device_battery_samples;

ALTER TABLE app.worker_jobs DROP CONSTRAINT ck_worker_jobs_kind;
ALTER TABLE app.worker_jobs ADD CONSTRAINT ck_worker_jobs_kind
    CHECK (kind IN (
        'check_in_due', 'check_in_missed', 'emergency_wave', 'confirmation_resume',
        'camera_look', 'nightly_sweep', 'sweep_aggregate', 'storm_check', 'watch',
        'ring_webhook_followup', 'ring_link_lapsed', 'change_applied',
        'member_invitation', 'data_export', 'ring_account_unlink', 'change_expired',
        'change_confirmation', 'ring_integration_completion', 'slo_evaluation',
        'alexa_change_report'
    ));

ALTER TABLE app.devices
    DROP CONSTRAINT ck_devices_package_watch_enabled_at,
    DROP COLUMN solar_fault_active,
    DROP COLUMN battery_fault_active,
    DROP COLUMN watching_status_reason,
    DROP COLUMN package_last_look_outcome,
    DROP COLUMN package_last_motion_look_at,
    DROP COLUMN package_last_look_at,
    DROP COLUMN package_last_confirmed_at,
    DROP COLUMN package_watch_enabled_at,
    DROP COLUMN package_consecutive_clear,
    DROP COLUMN package_present,
    DROP COLUMN package_last_crop_digest,
    DROP COLUMN package_crop_bbox,
    DROP COLUMN package_watch_enabled,
    DROP COLUMN is_solar;
