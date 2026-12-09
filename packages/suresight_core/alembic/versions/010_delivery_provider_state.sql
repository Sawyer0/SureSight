CREATE TABLE app.push_subscriptions (
    id UUID PRIMARY KEY,
    member_id UUID NOT NULL REFERENCES app.members(id) ON DELETE CASCADE,
    endpoint TEXT NOT NULL UNIQUE,
    p256dh_key TEXT NOT NULL,
    auth_secret TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_push_subscriptions_member ON app.push_subscriptions(member_id);

CREATE TABLE app.email_suppressions (
    email_address TEXT PRIMARY KEY CHECK (email_address = lower(email_address)),
    reason TEXT NOT NULL CHECK (reason IN ('bounce', 'complaint')),
    provider_event_id TEXT NOT NULL,
    suppressed_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE app.email_webhook_events (
    provider_event_id TEXT PRIMARY KEY,
    provider_message_id TEXT,
    event_type TEXT NOT NULL CHECK (event_type IN (
        'email.sent', 'email.delivered', 'email.delivery_delayed',
        'email.bounced', 'email.complained', 'email.failed'
    )),
    normalized_status TEXT NOT NULL CHECK (normalized_status IN ('sending', 'sent', 'failed')),
    received_at TIMESTAMPTZ NOT NULL
);

CREATE INDEX idx_email_webhook_message_id
    ON app.email_webhook_events (provider_message_id, received_at DESC)
    WHERE provider_message_id IS NOT NULL;

CREATE TABLE app.email_provider_daily_caps (
    provider TEXT NOT NULL CHECK (provider = 'resend'),
    usage_day DATE NOT NULL,
    sent_count INT NOT NULL CHECK (sent_count BETWEEN 0 AND 100),
    PRIMARY KEY (provider, usage_day)
);
