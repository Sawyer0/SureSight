ALTER TABLE app.deliveries
    DROP CONSTRAINT deliveries_kind_check,
    ADD CONSTRAINT deliveries_kind_check
    CHECK (kind IN (
        'check_in', 'emergency', 'watch', 'camera_check', 'nightly_sweep',
        'storm_check', 'message', 'confirmation', 'ring_link_lapsed'
    ));
