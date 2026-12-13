ALTER TABLE app.devices
    ADD COLUMN last_delivered_snapshot_key TEXT,
    ADD COLUMN last_delivered_snapshot_delivered_at TIMESTAMPTZ,
    ADD COLUMN last_delivered_snapshot_captured_at TIMESTAMPTZ,
    ADD CONSTRAINT ck_devices_delivered_snapshot_pair
        CHECK ((last_delivered_snapshot_key IS NULL) = (last_delivered_snapshot_delivered_at IS NULL)),
    ADD CONSTRAINT ck_devices_delivered_snapshot_key
        CHECK (
            last_delivered_snapshot_key IS NULL
            OR last_delivered_snapshot_key LIKE 'homes/%/camera-deliveries/%.jpg'
        );

GRANT UPDATE (
    last_delivered_snapshot_key,
    last_delivered_snapshot_delivered_at,
    last_delivered_snapshot_captured_at
)
    ON app.devices TO suresight_rw;
