CREATE TABLE app.sms_inbound_events (
    provider_message_id TEXT PRIMARY KEY,
    request_id TEXT NOT NULL CHECK (request_id ~ '^[0-7][0-9A-HJKMNP-TV-Z]{25}$'),
    member_id UUID REFERENCES app.members(id) ON DELETE SET NULL,
    normalized_action TEXT CHECK (normalized_action IN ('accept', 'decline')),
    result TEXT NOT NULL CHECK (result IN ('applied', 'queued', 'ignored')),
    received_at TIMESTAMPTZ NOT NULL
);

CREATE INDEX idx_sms_inbound_events_received
    ON app.sms_inbound_events (received_at DESC);
