ALTER TABLE app.devices
    ADD COLUMN package_incident_id UUID,
    ADD COLUMN package_followup_pair_count SMALLINT NOT NULL DEFAULT 0,
    ADD CONSTRAINT ck_devices_package_followup_pair_count
        CHECK (package_followup_pair_count BETWEEN 0 AND 3);

UPDATE app.devices
SET package_incident_id = gen_random_uuid()
WHERE package_present IS TRUE;
