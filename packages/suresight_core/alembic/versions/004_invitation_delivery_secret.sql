ALTER TABLE app.member_invitations
    ADD COLUMN token_key_version SMALLINT NOT NULL DEFAULT 1,
    ADD COLUMN token_enc BYTEA,
    ADD CONSTRAINT ck_member_invitation_token_key_version CHECK (token_key_version > 0),
    ADD CONSTRAINT ck_member_invitation_token_envelope
        CHECK (token_enc IS NULL OR octet_length(token_enc) >= 28);
