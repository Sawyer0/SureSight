DO $migration$
BEGIN
    IF EXISTS (SELECT 1 FROM app.camera_health_observations) THEN
        RAISE EXCEPTION
            'Cannot remove camera health idempotency records while observation history exists'
            USING ERRCODE = '55000';
    END IF;
END
$migration$;

DROP TABLE app.camera_health_observations;
