DELETE FROM app.auth_rate_limits WHERE scope IN ('waitlist_ip', 'waitlist_email');

ALTER TABLE app.auth_rate_limits
    DROP CONSTRAINT auth_rate_limits_scope_check;

ALTER TABLE app.auth_rate_limits
    ADD CONSTRAINT auth_rate_limits_scope_check
    CHECK (scope IN ('email', 'ip', 'ring_nonce', 'ring_ip'));

DELETE FROM app.email_provider_daily_caps WHERE provider = 'resend_waitlist';

ALTER TABLE app.email_provider_daily_caps
    DROP CONSTRAINT email_provider_daily_caps_provider_check;

ALTER TABLE app.email_provider_daily_caps
    ADD CONSTRAINT email_provider_daily_caps_provider_check
    CHECK (provider = 'resend');

ALTER TABLE app.email_provider_daily_caps
    DROP CONSTRAINT email_provider_daily_caps_sent_count_check;

ALTER TABLE app.email_provider_daily_caps
    ADD CONSTRAINT email_provider_daily_caps_sent_count_check
    CHECK (sent_count BETWEEN 0 AND 100);

DROP TABLE app.waitlist_signups;
