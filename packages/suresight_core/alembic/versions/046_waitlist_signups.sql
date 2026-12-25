CREATE TABLE app.waitlist_signups (
    id UUID PRIMARY KEY,
    email TEXT NOT NULL UNIQUE CHECK (email = lower(email) AND char_length(email) BETWEEN 3 AND 254),
    ring_camera_types TEXT[] NOT NULL DEFAULT '{}' CHECK (
        ring_camera_types <@ ARRAY[
            'doorbell', 'outdoor', 'indoor', 'battery', 'wired', 'not_sure'
        ]::text[]
    ),
    uses_alexa TEXT CHECK (uses_alexa IS NULL OR uses_alexa IN ('yes', 'no', 'considering')),
    top_priority TEXT CHECK (
        top_priority IS NULL OR top_priority IN (
            'package_waiting', 'camera_health', 'fewer_alerts', 'plain_english_answers'
        )
    ),
    utm_source TEXT CHECK (utm_source IS NULL OR char_length(utm_source) <= 120),
    utm_medium TEXT CHECK (utm_medium IS NULL OR char_length(utm_medium) <= 120),
    utm_campaign TEXT CHECK (utm_campaign IS NULL OR char_length(utm_campaign) <= 120),
    referrer TEXT CHECK (referrer IS NULL OR char_length(referrer) <= 300),
    mascot_season TEXT NOT NULL DEFAULT 'neutral' CHECK (mascot_season IN ('neutral', 'holiday')),
    survey_token_hash BYTEA,
    survey_token_expires_at TIMESTAMPTZ,
    unsubscribe_token_hash BYTEA,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL
);

CREATE INDEX idx_waitlist_signups_created_at
    ON app.waitlist_signups (created_at);

CREATE UNIQUE INDEX idx_waitlist_signups_unsubscribe_token
    ON app.waitlist_signups (unsubscribe_token_hash)
    WHERE unsubscribe_token_hash IS NOT NULL;

GRANT SELECT, INSERT, UPDATE, DELETE ON app.waitlist_signups TO suresight_rw;

ALTER TABLE app.auth_rate_limits
    DROP CONSTRAINT auth_rate_limits_scope_check;

ALTER TABLE app.auth_rate_limits
    ADD CONSTRAINT auth_rate_limits_scope_check
    CHECK (scope IN ('email', 'ip', 'ring_nonce', 'ring_ip', 'waitlist_ip', 'waitlist_email'));

ALTER TABLE app.email_provider_daily_caps
    DROP CONSTRAINT email_provider_daily_caps_provider_check;

ALTER TABLE app.email_provider_daily_caps
    ADD CONSTRAINT email_provider_daily_caps_provider_check
    CHECK (provider IN ('resend', 'resend_waitlist'));

ALTER TABLE app.email_provider_daily_caps
    DROP CONSTRAINT email_provider_daily_caps_sent_count_check;

ALTER TABLE app.email_provider_daily_caps
    ADD CONSTRAINT email_provider_daily_caps_sent_count_check
    CHECK (
        (provider = 'resend' AND sent_count BETWEEN 0 AND 100)
        OR (provider = 'resend_waitlist' AND sent_count >= 0)
    );
