ALTER TABLE app.devices
    DROP CONSTRAINT ck_devices_delivered_snapshot_key,
    DROP CONSTRAINT ck_devices_delivered_snapshot_pair,
    DROP COLUMN last_delivered_snapshot_captured_at,
    DROP COLUMN last_delivered_snapshot_delivered_at,
    DROP COLUMN last_delivered_snapshot_key;
