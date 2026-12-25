ALTER TABLE app.auth_rate_limits
    DROP CONSTRAINT auth_rate_limits_scope_check;

ALTER TABLE app.auth_rate_limits
    ADD CONSTRAINT auth_rate_limits_scope_check
    CHECK (scope IN ('email', 'ip', 'ring_nonce'));

CREATE INDEX idx_auth_rate_limits_window_started_at
    ON app.auth_rate_limits (window_started_at);
