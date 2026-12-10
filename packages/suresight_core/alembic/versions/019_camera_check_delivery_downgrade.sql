DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM app.deliveries WHERE kind = 'camera_check') THEN
        RAISE EXCEPTION 'Cannot downgrade while camera_check delivery records exist';
    END IF;
    ALTER TABLE app.deliveries
        DROP CONSTRAINT deliveries_kind_check,
        ADD CONSTRAINT deliveries_kind_check
        CHECK (kind IN (
            'check_in', 'emergency', 'watch', 'nightly_sweep', 'storm_check',
            'message', 'confirmation', 'ring_link_lapsed'
        ));
END $$;
