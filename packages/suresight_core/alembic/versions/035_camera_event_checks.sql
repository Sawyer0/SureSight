ALTER TABLE app.devices
    ADD COLUMN human_event_check_enabled BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN human_event_check_notify_member_ids UUID[] NOT NULL DEFAULT ARRAY[]::UUID[],
    ADD COLUMN vehicle_event_check_enabled BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN vehicle_event_check_notify_member_ids UUID[] NOT NULL DEFAULT ARRAY[]::UUID[],
    ADD CONSTRAINT ck_devices_human_event_check_recipients
        CHECK (app.array_items_unique(human_event_check_notify_member_ids)),
    ADD CONSTRAINT ck_devices_vehicle_event_check_recipients
        CHECK (app.array_items_unique(vehicle_event_check_notify_member_ids));

CREATE TRIGGER trg_devices_event_check_notification_members_same_home
    BEFORE INSERT OR UPDATE OF
        human_event_check_notify_member_ids, vehicle_event_check_notify_member_ids
    ON app.devices
    FOR EACH ROW
    EXECUTE FUNCTION app.validate_home_notification_members(
        'human_event_check_notify_member_ids', 'vehicle_event_check_notify_member_ids'
    );

ALTER TABLE app.worker_jobs DROP CONSTRAINT ck_worker_jobs_kind;
ALTER TABLE app.worker_jobs ADD CONSTRAINT ck_worker_jobs_kind
    CHECK (kind IN (
        'check_in_due', 'check_in_missed', 'emergency_wave', 'confirmation_resume',
        'camera_look', 'nightly_sweep', 'sweep_aggregate', 'storm_check', 'watch',
        'ring_webhook_followup', 'ring_link_lapsed', 'change_applied',
        'member_invitation', 'data_export', 'ring_account_unlink', 'change_expired',
        'change_confirmation', 'ring_integration_completion', 'slo_evaluation',
        'alexa_change_report', 'battery_solar_sample', 'package_watch', 'camera_event_check'
    ));
