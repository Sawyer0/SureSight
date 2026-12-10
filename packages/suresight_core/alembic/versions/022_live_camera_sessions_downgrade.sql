DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM app.live_camera_sessions WHERE status = 'active'
    ) THEN
        RAISE EXCEPTION 'Cannot downgrade while active live camera sessions exist';
    END IF;
END $$;

REVOKE SELECT, INSERT, UPDATE, DELETE ON app.live_camera_sessions FROM suresight_rw;
DROP TABLE app.live_camera_sessions;
