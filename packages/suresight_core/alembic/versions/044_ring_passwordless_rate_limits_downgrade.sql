DELETE FROM app.auth_rate_limits WHERE scope = 'ring_nonce';

DROP INDEX IF EXISTS app.idx_auth_rate_limits_window_started_at;

ALTER TABLE app.auth_rate_limits
    DROP CONSTRAINT auth_rate_limits_scope_check;

ALTER TABLE app.auth_rate_limits
    ADD CONSTRAINT auth_rate_limits_scope_check
    CHECK (scope IN ('email', 'ip'));
