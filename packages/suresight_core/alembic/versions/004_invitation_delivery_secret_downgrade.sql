ALTER TABLE app.member_invitations
    DROP CONSTRAINT ck_member_invitation_token_envelope,
    DROP CONSTRAINT ck_member_invitation_token_key_version,
    DROP COLUMN token_enc,
    DROP COLUMN token_key_version;
