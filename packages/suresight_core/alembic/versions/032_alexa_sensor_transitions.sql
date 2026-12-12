CREATE TABLE app.alexa_virtual_sensor_transitions (
    id UUID PRIMARY KEY,
    home_id UUID NOT NULL REFERENCES app.homes(id) ON DELETE CASCADE,
    sensor_id UUID NOT NULL REFERENCES app.alexa_virtual_sensors(id) ON DELETE CASCADE,
    request_id TEXT,
    from_state TEXT NOT NULL CHECK (from_state IN ('DETECTED', 'NOT_DETECTED')),
    to_state TEXT NOT NULL CHECK (to_state IN ('DETECTED', 'NOT_DETECTED')),
    occurred_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT ck_alexa_virtual_sensor_transition_changes_state CHECK (from_state <> to_state)
);

CREATE INDEX idx_alexa_sensor_transitions_home_time
    ON app.alexa_virtual_sensor_transitions (home_id, occurred_at DESC, id DESC);
CREATE INDEX idx_alexa_sensor_transitions_sensor_time
    ON app.alexa_virtual_sensor_transitions (sensor_id, occurred_at DESC);
CREATE UNIQUE INDEX uq_alexa_sensor_transitions_request
    ON app.alexa_virtual_sensor_transitions (sensor_id, request_id)
    WHERE request_id IS NOT NULL;

GRANT SELECT, INSERT ON app.alexa_virtual_sensor_transitions TO suresight_rw;
GRANT SELECT ON app.alexa_virtual_sensor_transitions TO suresight_ro;
