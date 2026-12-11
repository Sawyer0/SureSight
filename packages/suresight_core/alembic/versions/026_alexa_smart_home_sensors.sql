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

ALTER TABLE app.home_consents DROP CONSTRAINT home_consents_purpose_check;
ALTER TABLE app.home_consents ADD CONSTRAINT ck_home_consents_purpose
    CHECK (purpose IN ('check_ins', 'look_in', 'virtual_sensors'));

ALTER TABLE app.homes
    ADD COLUMN virtual_sensor_checkin_enabled BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN anything_counts_enabled BOOLEAN NOT NULL DEFAULT TRUE;

CREATE TABLE app.alexa_smart_home_links (
    id UUID PRIMARY KEY,
    home_id UUID NOT NULL UNIQUE REFERENCES app.homes(id) ON DELETE CASCADE,
    lwa_user_id TEXT NOT NULL UNIQUE,
    access_token_enc BYTEA NOT NULL,
    refresh_token_enc BYTEA NOT NULL,
    key_version SMALLINT NOT NULL CHECK (key_version > 0),
    access_expires_at TIMESTAMPTZ NOT NULL,
    event_gateway_url TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('active', 'broken')),
    last_error TEXT,
    updated_at TIMESTAMPTZ NOT NULL
);

REVOKE ALL ON app.alexa_smart_home_links FROM suresight_ro;
GRANT SELECT, INSERT, UPDATE, DELETE ON app.alexa_smart_home_links TO suresight_rw;

CREATE TABLE app.alexa_virtual_sensors (
    id UUID PRIMARY KEY,
    home_id UUID NOT NULL REFERENCES app.homes(id) ON DELETE CASCADE,
    device_id UUID,
    sensor_kind TEXT NOT NULL CHECK (sensor_kind IN (
        'camera_watching', 'camera_needs_light', 'all_cameras_watching',
        'package_waiting', 'check_in_trigger'
    )),
    endpoint_id TEXT NOT NULL UNIQUE,
    friendly_name TEXT NOT NULL,
    current_state TEXT NOT NULL CHECK (current_state IN ('DETECTED', 'NOT_DETECTED')),
    last_changed_at TIMESTAMPTZ NOT NULL,
    last_reported_at TIMESTAMPTZ,
    CONSTRAINT fk_alexa_virtual_sensors_device_home
        FOREIGN KEY (home_id, device_id)
        REFERENCES app.devices (home_id, id) ON DELETE CASCADE,
    CONSTRAINT uq_alexa_virtual_sensor_device
        UNIQUE (home_id, sensor_kind, device_id)
);

CREATE UNIQUE INDEX uq_alexa_virtual_sensor_home_kind
    ON app.alexa_virtual_sensors (home_id, sensor_kind)
    WHERE device_id IS NULL;
CREATE INDEX idx_alexa_virtual_sensors_home ON app.alexa_virtual_sensors (home_id);
