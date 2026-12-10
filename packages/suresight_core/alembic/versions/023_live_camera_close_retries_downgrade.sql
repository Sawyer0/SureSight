ALTER TABLE app.live_camera_sessions
    DROP COLUMN close_retry_at,
    DROP COLUMN close_attempts;
