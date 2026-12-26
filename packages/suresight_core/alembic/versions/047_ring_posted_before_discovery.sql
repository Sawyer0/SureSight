ALTER TABLE app.unclaimed_ring_tokens
    ADD COLUMN ring_posted BOOLEAN NOT NULL DEFAULT FALSE;
