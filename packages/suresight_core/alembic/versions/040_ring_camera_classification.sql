ALTER TABLE app.devices
    ADD COLUMN is_camera BOOLEAN NOT NULL DEFAULT FALSE;

UPDATE app.devices
SET is_camera = TRUE;
