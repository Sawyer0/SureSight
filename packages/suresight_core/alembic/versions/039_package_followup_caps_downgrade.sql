ALTER TABLE app.devices
    DROP CONSTRAINT ck_devices_package_followup_pair_count,
    DROP COLUMN package_followup_pair_count,
    DROP COLUMN package_incident_id;
