CREATE TABLE app.ring_device_coverage (
    device_id UUID PRIMARY KEY REFERENCES app.devices(id) ON DELETE CASCADE,
    home_id UUID NOT NULL REFERENCES app.homes(id) ON DELETE CASCADE,
    ring_device_id TEXT NOT NULL,
    ring_location_id TEXT NOT NULL,
    coverage_status TEXT NOT NULL
        CHECK (coverage_status IN ('trialing', 'active', 'lapsed')),
    source_updated_at TIMESTAMPTZ NOT NULL,
    refreshed_at TIMESTAMPTZ NOT NULL,
    UNIQUE (home_id, ring_device_id),
    FOREIGN KEY (home_id, device_id) REFERENCES app.devices(home_id, id) ON DELETE CASCADE
);

CREATE INDEX idx_ring_device_coverage_freshness
    ON app.ring_device_coverage (refreshed_at);
