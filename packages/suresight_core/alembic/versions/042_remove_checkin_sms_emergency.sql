-- Obsolete queue rows may be parents of retained jobs. Detach retained children first.
UPDATE app.worker_jobs
SET parent_job_id = NULL
WHERE parent_job_id IN (
    SELECT id FROM app.worker_jobs
    WHERE kind IN ('check_in_due', 'check_in_missed', 'emergency_wave')
);
DELETE FROM app.worker_jobs
WHERE kind IN ('check_in_due', 'check_in_missed', 'emergency_wave');

DELETE FROM app.deliveries WHERE kind IN ('check_in', 'emergency') OR channel = 'text';
DELETE FROM app.pending_confirmations WHERE channel = 'sms';
ALTER TABLE app.pending_confirmations
    DROP CONSTRAINT pending_confirmations_channel_check,
    ADD CONSTRAINT pending_confirmations_channel_check CHECK (channel IN ('app', 'alexa'));
UPDATE app.members SET channels = array_remove(channels, 'sms') WHERE 'sms' = ANY(channels);
DROP INDEX app.idx_deliveries_ref_id_sent;
ALTER TABLE app.deliveries
    DROP CONSTRAINT deliveries_ref_id_fkey,
    DROP CONSTRAINT deliveries_kind_check,
    DROP CONSTRAINT deliveries_channel_check,
    DROP CONSTRAINT deliveries_check,
    DROP COLUMN ref_id,
    ADD CONSTRAINT deliveries_kind_check CHECK (kind IN (
        'watch', 'camera_check', 'nightly_sweep', 'storm_check', 'message',
        'confirmation', 'ring_link_lapsed', 'condition_alert'
    )),
    ADD CONSTRAINT deliveries_channel_check CHECK (channel IN ('push', 'email', 'alexa'));

DROP TABLE app.emergencies;
DROP TABLE app.check_ins;
DROP TABLE app.slo_evaluations;

DELETE FROM app.home_consents WHERE purpose = 'check_ins' OR channel = 'sms';
ALTER TABLE app.home_consents
    DROP CONSTRAINT ck_home_consents_purpose,
    DROP CONSTRAINT home_consents_channel_check,
    ADD CONSTRAINT ck_home_consents_purpose CHECK (purpose IN ('look_in', 'virtual_sensors')),
    ADD CONSTRAINT home_consents_channel_check CHECK (channel IN ('app', 'alexa'));

DELETE FROM app.alexa_virtual_sensors WHERE sensor_kind = 'check_in_trigger';
ALTER TABLE app.alexa_virtual_sensors
    DROP CONSTRAINT alexa_virtual_sensors_sensor_kind_check,
    ADD CONSTRAINT alexa_virtual_sensors_sensor_kind_check CHECK (sensor_kind IN (
        'camera_watching', 'camera_needs_light', 'all_cameras_watching', 'package_waiting'
    ));

DELETE FROM app.home_ref_counters WHERE entity_kind IN ('check_in', 'emergency');
ALTER TABLE app.home_ref_counters
    DROP CONSTRAINT home_ref_counters_entity_kind_check,
    ADD CONSTRAINT home_ref_counters_entity_kind_check
        CHECK (entity_kind IN ('member', 'device', 'change'));
DELETE FROM app.usage_counters WHERE kind = 'extra_check_in';
ALTER TABLE app.usage_counters
    DROP CONSTRAINT usage_counters_kind_check,
    ADD CONSTRAINT usage_counters_kind_check
        CHECK (kind IN ('invite_link', 'camera_check', 'battery_watch'));

ALTER TABLE app.worker_jobs DROP CONSTRAINT ck_worker_jobs_kind;
ALTER TABLE app.worker_jobs ADD CONSTRAINT ck_worker_jobs_kind CHECK (kind IN (
    'confirmation_resume', 'camera_look', 'nightly_sweep', 'sweep_aggregate', 'storm_check',
    'watch', 'ring_webhook_followup', 'ring_link_lapsed', 'change_applied', 'member_invitation',
    'data_export', 'ring_account_unlink', 'change_expired', 'change_confirmation',
    'ring_integration_completion', 'alexa_change_report',
    'battery_solar_sample', 'package_watch', 'camera_event_check', 'condition_alert_delivery'
));

ALTER TABLE app.homes
    DROP CONSTRAINT ck_homes_checkin_days,
    DROP CONSTRAINT ck_homes_checkin_channel,
    DROP COLUMN checkin_time_local,
    DROP COLUMN checkin_wait_minutes,
    DROP COLUMN checkin_days,
    DROP COLUMN checkin_channel,
    DROP COLUMN checkins_enabled,
    DROP COLUMN virtual_sensor_checkin_enabled;

DROP INDEX app.idx_members_home_escalation;
ALTER TABLE app.members DROP COLUMN gets, DROP COLUMN escalation_rank;

DROP TABLE app.sms_inbound_events;
DROP TABLE app.phone_verification_rate_limits;
DROP TABLE app.phone_verification_challenges;
DROP TRIGGER clear_phone_verification_on_change ON app.users;
DROP FUNCTION app.clear_phone_verification_on_change();
ALTER TABLE app.users
    DROP CONSTRAINT users_verified_phone_present,
    DROP COLUMN phone_verified_at,
    DROP COLUMN phone_e164;
