CREATE TABLE app.email_login_codes (
    id UUID PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES app.users(id) ON DELETE CASCADE,
    code_hash BYTEA NOT NULL,
    requested_ip_hash BYTEA NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    attempt_count SMALLINT NOT NULL DEFAULT 0 CHECK (attempt_count BETWEEN 0 AND 5),
    consumed_at TIMESTAMPTZ,
    CHECK (expires_at > created_at)
);

CREATE INDEX idx_email_login_codes_active
    ON app.email_login_codes (user_id, expires_at DESC)
    WHERE consumed_at IS NULL;

CREATE TABLE app.auth_rate_limits (
    scope TEXT NOT NULL CHECK (scope IN ('email', 'ip')),
    subject_hash BYTEA NOT NULL,
    window_started_at TIMESTAMPTZ NOT NULL,
    request_count SMALLINT NOT NULL CHECK (request_count BETWEEN 1 AND 20),
    PRIMARY KEY (scope, subject_hash, window_started_at)
);

CREATE TABLE app.web_sessions (
    id UUID PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES app.users(id) ON DELETE CASCADE,
    token_hash BYTEA NOT NULL UNIQUE,
    created_at TIMESTAMPTZ NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    revoked_at TIMESTAMPTZ,
    CHECK (expires_at > created_at)
);

CREATE INDEX idx_web_sessions_user_active
    ON app.web_sessions (user_id, expires_at DESC)
    WHERE revoked_at IS NULL;
