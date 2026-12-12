ALTER TABLE app.devices
    ADD COLUMN package_baseline_signature BYTEA,
    ADD COLUMN package_present_signature BYTEA,
    ADD CONSTRAINT ck_devices_package_baseline_signature_size
        CHECK (package_baseline_signature IS NULL
               OR octet_length(package_baseline_signature) = 4096),
    ADD CONSTRAINT ck_devices_package_present_signature_size
        CHECK (package_present_signature IS NULL
               OR octet_length(package_present_signature) = 4096);
