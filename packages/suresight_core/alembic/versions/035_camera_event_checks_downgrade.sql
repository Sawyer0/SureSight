DROP TRIGGER trg_devices_event_check_notification_members_same_home ON app.devices;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM app.worker_jobs WHERE kind = 'camera_event_check') THEN
        RAISE EXCEPTION 'Camera event-check jobs must be retained before downgrading this revision';
    END IF;
END
$$;

ALTER TABLE app.worker_jobs DROP CONSTRAINT ck_worker_jobs_kind;
ALTER TABLE app.worker_jobs ADD CONSTRAINT ck_worker_jobs_kind
    CHECK (kind IN (
        'check_in_due', 'check_in_missed', 'emergency_wave', 'confirmation_resume',
        'camera_look', 'nightly_sweep', 'sweep_aggregate', 'storm_check', 'watch',
        'ring_webhook_followup', 'ring_link_lapsed', 'change_applied',
        'member_invitation', 'data_export', 'ring_account_unlink', 'change_expired',
        'change_confirmation', 'ring_integration_completion', 'slo_evaluation',
        'alexa_change_report', 'battery_solar_sample', 'package_watch'
    ));

ALTER TABLE app.devices
    DROP CONSTRAINT ck_devices_human_event_check_recipients,
    DROP CONSTRAINT ck_devices_vehicle_event_check_recipients,
    DROP COLUMN human_event_check_enabled,
    DROP COLUMN human_event_check_notify_member_ids,
    DROP COLUMN vehicle_event_check_enabled,
    DROP COLUMN vehicle_event_check_notify_member_ids;
