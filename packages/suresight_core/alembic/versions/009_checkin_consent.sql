ALTER TABLE app.homes
    ADD COLUMN checkins_enabled BOOLEAN NOT NULL DEFAULT FALSE;

CREATE TABLE app.home_consents (
    home_id UUID NOT NULL REFERENCES app.homes(id) ON DELETE CASCADE,
    member_id UUID NOT NULL REFERENCES app.members(id) ON DELETE CASCADE,
    purpose TEXT NOT NULL CHECK (purpose IN ('check_ins', 'look_in')),
    accepted_at TIMESTAMPTZ NOT NULL,
    channel TEXT NOT NULL CHECK (channel IN ('app', 'sms', 'alexa')),
    consent_text_version TEXT NOT NULL CHECK (length(consent_text_version) BETWEEN 1 AND 80),
    revoked_at TIMESTAMPTZ,
    PRIMARY KEY (home_id, member_id, purpose),
    CHECK (revoked_at IS NULL OR revoked_at >= accepted_at)
);

CREATE INDEX idx_home_consents_active
    ON app.home_consents(home_id, purpose)
    WHERE revoked_at IS NULL;

ALTER TABLE app.check_ins DROP CONSTRAINT check_ins_status_check;
ALTER TABLE app.check_ins ADD CONSTRAINT ck_check_ins_status
    CHECK (status IN ('scheduled', 'prompted', 'confirmed', 'missed', 'canceled', 'away', 'later_used'));
