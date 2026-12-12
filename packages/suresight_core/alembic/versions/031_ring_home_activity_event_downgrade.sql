DO $migration$
BEGIN
    IF EXISTS (SELECT 1 FROM app.home_activity_events) THEN
        RAISE EXCEPTION
            'Cannot remove Ring activity projection while retained activity records exist'
            USING ERRCODE = '55000';
    END IF;
END
$migration$;

DROP TABLE app.home_activity_events;
