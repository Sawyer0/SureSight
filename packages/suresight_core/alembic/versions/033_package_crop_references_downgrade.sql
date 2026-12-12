ALTER TABLE app.devices
    DROP CONSTRAINT ck_devices_package_present_signature_size,
    DROP CONSTRAINT ck_devices_package_baseline_signature_size,
    DROP COLUMN package_present_signature,
    DROP COLUMN package_baseline_signature;
