CREATE TABLE app.unclaimed_ring_tokens (
    id                  UUID PRIMARY KEY,
    account_id_hash     TEXT NOT NULL UNIQUE
                        CHECK (account_id_hash ~ '^[a-f0-9]{64}$'),
    ring_account_id     TEXT NOT NULL,
    ring_location_id    TEXT,
    access_token_enc    BYTEA NOT NULL CHECK (octet_length(access_token_enc) >= 28),
    refresh_token_enc   BYTEA NOT NULL CHECK (octet_length(refresh_token_enc) >= 28),
    key_version         SMALLINT NOT NULL DEFAULT 1 CHECK (key_version > 0),
    access_expires_at   TIMESTAMPTZ NOT NULL,
    expires_at          TIMESTAMPTZ NOT NULL,
    claimed_at          TIMESTAMPTZ,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT ck_unclaimed_ring_token_expiry CHECK (expires_at > created_at)
);

CREATE INDEX idx_unclaimed_ring_tokens_expires
    ON app.unclaimed_ring_tokens (expires_at)
    WHERE claimed_at IS NULL;
