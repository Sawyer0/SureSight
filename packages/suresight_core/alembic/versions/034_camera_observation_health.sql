CREATE TABLE app.camera_health_observations (
    home_id UUID NOT NULL REFERENCES app.homes(id) ON DELETE CASCADE,
    device_id UUID NOT NULL REFERENCES app.devices(id) ON DELETE CASCADE,
    observation_key TEXT NOT NULL CHECK (length(observation_key) BETWEEN 1 AND 200),
    outcome TEXT NOT NULL CHECK (outcome IN (
        'CAMERA_CANT_SEE', 'CAMERA_MOVED', 'clear', 'clear_no_change', 'completed'
    )),
    observed_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (device_id, observation_key),
    CONSTRAINT fk_camera_health_observations_device_home
        FOREIGN KEY (home_id, device_id) REFERENCES app.devices(home_id, id) ON DELETE CASCADE
);

CREATE INDEX idx_camera_health_observations_home_observed
    ON app.camera_health_observations (home_id, observed_at DESC);

GRANT SELECT, INSERT ON app.camera_health_observations TO suresight_rw;
GRANT SELECT ON app.camera_health_observations TO suresight_ro;
