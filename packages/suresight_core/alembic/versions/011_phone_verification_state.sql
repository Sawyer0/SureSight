ALTER TABLE app.users
    ADD COLUMN phone_verified_at TIMESTAMPTZ,
    ADD CONSTRAINT users_verified_phone_present
        CHECK (phone_verified_at IS NULL OR phone_e164 IS NOT NULL);

CREATE FUNCTION app.clear_phone_verification_on_change() RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF NEW.phone_e164 IS DISTINCT FROM OLD.phone_e164 THEN
        NEW.phone_verified_at := NULL;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER clear_phone_verification_on_change
    BEFORE UPDATE OF phone_e164 ON app.users
    FOR EACH ROW
    EXECUTE FUNCTION app.clear_phone_verification_on_change();

CREATE TABLE app.phone_verification_challenges (
    id UUID PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES app.users(id) ON DELETE CASCADE,
    phone_e164 TEXT NOT NULL CHECK (phone_e164 ~ '^[+][1-9][0-9]{7,14}$'),
    code_hash BYTEA NOT NULL CHECK (octet_length(code_hash) = 32),
    requested_ip_hash BYTEA NOT NULL CHECK (octet_length(requested_ip_hash) = 32),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ NOT NULL,
    attempt_count SMALLINT NOT NULL DEFAULT 0 CHECK (attempt_count BETWEEN 0 AND 5),
    state TEXT NOT NULL DEFAULT 'pending'
        CHECK (state IN ('pending', 'verified', 'locked', 'expired', 'cancelled')),
    verified_at TIMESTAMPTZ,
    CHECK (expires_at > created_at),
    CHECK (expires_at <= created_at + INTERVAL '10 minutes'),
    CHECK ((state = 'verified') = (verified_at IS NOT NULL))
);

CREATE UNIQUE INDEX idx_phone_challenges_one_pending_per_user
    ON app.phone_verification_challenges (user_id)
    WHERE state = 'pending';

CREATE INDEX idx_phone_challenges_expiry
    ON app.phone_verification_challenges (expires_at)
    WHERE state = 'pending';

CREATE TABLE app.phone_verification_rate_limits (
    scope TEXT NOT NULL CHECK (scope IN ('phone', 'ip')),
    subject_hash BYTEA NOT NULL CHECK (octet_length(subject_hash) = 32),
    window_started_at TIMESTAMPTZ NOT NULL,
    request_count SMALLINT NOT NULL CHECK (request_count >= 0),
    PRIMARY KEY (scope, subject_hash, window_started_at)
);

CREATE INDEX idx_phone_verification_rate_limits_window
    ON app.phone_verification_rate_limits (window_started_at);
