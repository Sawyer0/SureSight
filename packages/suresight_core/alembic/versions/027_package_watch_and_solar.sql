ALTER TABLE app.devices
    ADD COLUMN is_solar BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN package_watch_enabled BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN package_watch_enabled_at TIMESTAMPTZ,
    ADD COLUMN package_crop_bbox JSONB,
    ADD COLUMN package_last_crop_digest TEXT,
    ADD COLUMN package_present BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN package_consecutive_clear SMALLINT NOT NULL DEFAULT 0
        CHECK (package_consecutive_clear >= 0),
    ADD COLUMN package_last_confirmed_at TIMESTAMPTZ,
    ADD COLUMN package_last_motion_look_at TIMESTAMPTZ,
    ADD COLUMN package_last_look_at TIMESTAMPTZ,
    ADD COLUMN package_last_look_outcome TEXT,
    ADD COLUMN watching_status_reason TEXT,
    ADD COLUMN battery_fault_active BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN solar_fault_active BOOLEAN NOT NULL DEFAULT FALSE,
    ADD CONSTRAINT ck_devices_package_watch_enabled_at
        CHECK (package_watch_enabled IS FALSE OR package_watch_enabled_at IS NOT NULL);

CREATE TABLE app.device_battery_samples (
    id BIGSERIAL PRIMARY KEY,
    home_id UUID NOT NULL REFERENCES app.homes(id) ON DELETE CASCADE,
    device_id UUID NOT NULL,
    battery_pct SMALLINT NOT NULL CHECK (battery_pct BETWEEN 0 AND 100),
    sampled_at TIMESTAMPTZ NOT NULL,
    is_daytime BOOLEAN,
    outdoor_temperature_c NUMERIC(5, 2),
    FOREIGN KEY (home_id, device_id)
        REFERENCES app.devices (home_id, id) ON DELETE CASCADE
);
CREATE INDEX idx_device_battery_samples_device_time
    ON app.device_battery_samples (device_id, sampled_at DESC);

CREATE TABLE app.device_solar_daily_nets (
    home_id UUID NOT NULL REFERENCES app.homes(id) ON DELETE CASCADE,
    device_id UUID NOT NULL,
    local_date DATE NOT NULL,
    daytime_gain SMALLINT NOT NULL,
    overnight_drain SMALLINT NOT NULL,
    net_pct SMALLINT NOT NULL,
    end_battery_pct SMALLINT NOT NULL CHECK (end_battery_pct BETWEEN 0 AND 100),
    below_freezing BOOLEAN NOT NULL,
    PRIMARY KEY (device_id, local_date),
    FOREIGN KEY (home_id, device_id)
        REFERENCES app.devices (home_id, id) ON DELETE CASCADE
);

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
