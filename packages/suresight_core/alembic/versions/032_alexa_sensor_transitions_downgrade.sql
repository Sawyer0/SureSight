DO $migration$
BEGIN
    IF EXISTS (SELECT 1 FROM app.alexa_virtual_sensor_transitions) THEN
        RAISE EXCEPTION
            'Cannot remove Alexa sensor transitions while transition history exists'
            USING ERRCODE = '55000';
    END IF;
END
$migration$;

DROP TABLE app.alexa_virtual_sensor_transitions;
