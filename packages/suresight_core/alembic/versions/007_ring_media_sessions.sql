ALTER TABLE app.ring_links
    ADD CONSTRAINT uq_ring_links_home_id UNIQUE (home_id, id);

ALTER TABLE app.devices
    ADD CONSTRAINT uq_devices_home_id UNIQUE (home_id, id);

CREATE TABLE app.ring_media_sessions (
    id              UUID PRIMARY KEY,
    home_id         UUID NOT NULL REFERENCES app.homes(id) ON DELETE CASCADE,
    ring_link_id    UUID NOT NULL,
    device_id       UUID NOT NULL,
    status          TEXT NOT NULL DEFAULT 'active'
                    CHECK (status IN ('active', 'terminated', 'completed', 'failed')),
    expires_at      TIMESTAMPTZ NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    ended_at        TIMESTAMPTZ,
    CONSTRAINT fk_ring_media_sessions_link_home
        FOREIGN KEY (home_id, ring_link_id)
        REFERENCES app.ring_links (home_id, id) ON DELETE CASCADE,
    CONSTRAINT fk_ring_media_sessions_device_home
        FOREIGN KEY (home_id, device_id)
        REFERENCES app.devices (home_id, id) ON DELETE CASCADE,
    CONSTRAINT ck_ring_media_session_lifecycle CHECK (
        (status = 'active' AND ended_at IS NULL)
        OR (status <> 'active' AND ended_at IS NOT NULL)
    ),
    CONSTRAINT ck_ring_media_session_expiry CHECK (expires_at > created_at)
);

CREATE INDEX idx_ring_media_sessions_active_link
    ON app.ring_media_sessions (ring_link_id, expires_at)
    WHERE status = 'active';
