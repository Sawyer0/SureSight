ALTER TABLE app.live_camera_sessions
    ADD COLUMN close_attempts INT NOT NULL DEFAULT 0
        CHECK (close_attempts BETWEEN 0 AND 5),
    ADD COLUMN close_retry_at TIMESTAMPTZ NOT NULL DEFAULT now();
