ALTER TABLE app.users
    ADD COLUMN phone_e164 TEXT UNIQUE,
    ADD COLUMN phone_verified_at TIMESTAMPTZ,
    ADD CONSTRAINT users_verified_phone_present
        CHECK (phone_verified_at IS NULL OR phone_e164 IS NOT NULL);
CREATE FUNCTION app.clear_phone_verification_on_change() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.phone_e164 IS DISTINCT FROM OLD.phone_e164 THEN
        NEW.phone_verified_at := NULL;
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER clear_phone_verification_on_change
    BEFORE UPDATE OF phone_e164 ON app.users
    FOR EACH ROW EXECUTE FUNCTION app.clear_phone_verification_on_change();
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
    ON app.phone_verification_challenges (user_id) WHERE state = 'pending';
CREATE INDEX idx_phone_challenges_expiry
    ON app.phone_verification_challenges (expires_at) WHERE state = 'pending';
CREATE TABLE app.phone_verification_rate_limits (
    scope TEXT NOT NULL,
    subject_hash BYTEA NOT NULL,
    window_started_at TIMESTAMPTZ NOT NULL,
    request_count INT NOT NULL CHECK (request_count >= 0),
    PRIMARY KEY (scope, subject_hash, window_started_at)
);
CREATE INDEX idx_phone_verification_rate_limits_window
    ON app.phone_verification_rate_limits (window_started_at);
CREATE TABLE app.sms_inbound_events (
    provider_message_id TEXT PRIMARY KEY,
    member_id UUID REFERENCES app.members(id) ON DELETE SET NULL,
    result TEXT NOT NULL,
    received_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX idx_sms_inbound_events_received ON app.sms_inbound_events (received_at DESC);
GRANT SELECT, INSERT, UPDATE, DELETE ON app.phone_verification_challenges TO suresight_rw;
GRANT SELECT, INSERT, UPDATE, DELETE ON app.phone_verification_rate_limits TO suresight_rw;
GRANT SELECT, INSERT ON app.sms_inbound_events TO suresight_rw;

ALTER TABLE app.homes
    ADD COLUMN checkin_time_local TIME NOT NULL DEFAULT TIME '09:00:00',
    ADD COLUMN checkin_wait_minutes INT NOT NULL DEFAULT 30 CHECK (checkin_wait_minutes BETWEEN 5 AND 240),
    ADD COLUMN checkin_days SMALLINT[] NOT NULL DEFAULT ARRAY[1, 2, 3, 4, 5, 6, 7]::SMALLINT[],
    ADD COLUMN checkin_channel TEXT NOT NULL DEFAULT 'alexa',
    ADD COLUMN checkins_enabled BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN virtual_sensor_checkin_enabled BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE app.homes
    ADD CONSTRAINT ck_homes_checkin_days
        CHECK (cardinality(checkin_days) BETWEEN 1 AND 7
            AND checkin_days <@ ARRAY[1, 2, 3, 4, 5, 6, 7]::SMALLINT[]
            AND app.array_items_unique(checkin_days)),
    ADD CONSTRAINT ck_homes_checkin_channel
        CHECK (checkin_channel IN ('alexa', 'text', 'push', 'email'));
ALTER TABLE app.members
    ADD COLUMN escalation_rank INT CHECK (escalation_rank IS NULL OR escalation_rank >= 1),
    ADD COLUMN gets TEXT[] NOT NULL DEFAULT ARRAY['emergencies']::TEXT[];
CREATE INDEX idx_members_home_escalation ON app.members (home_id, escalation_rank)
    WHERE invite_status = 'accepted' AND escalation_rank IS NOT NULL;

ALTER TABLE app.home_ref_counters
    DROP CONSTRAINT home_ref_counters_entity_kind_check,
    ADD CONSTRAINT home_ref_counters_entity_kind_check
        CHECK (entity_kind IN ('member', 'device', 'change', 'check_in', 'emergency'));
ALTER TABLE app.usage_counters
    DROP CONSTRAINT usage_counters_kind_check,
    ADD CONSTRAINT usage_counters_kind_check
        CHECK (kind IN ('extra_check_in', 'invite_link', 'camera_check', 'battery_watch'));
ALTER TABLE app.worker_jobs DROP CONSTRAINT ck_worker_jobs_kind;
ALTER TABLE app.worker_jobs ADD CONSTRAINT ck_worker_jobs_kind CHECK (kind IN (
    'check_in_due', 'check_in_missed', 'emergency_wave', 'confirmation_resume', 'camera_look',
    'nightly_sweep', 'sweep_aggregate', 'storm_check', 'watch', 'ring_webhook_followup',
    'ring_link_lapsed', 'change_applied', 'member_invitation', 'data_export',
    'ring_account_unlink', 'change_expired', 'change_confirmation',
    'ring_integration_completion', 'slo_evaluation', 'alexa_change_report',
    'battery_solar_sample', 'package_watch', 'camera_event_check', 'condition_alert_delivery'
));
CREATE TABLE app.check_ins (
    id UUID PRIMARY KEY,
    home_id UUID NOT NULL REFERENCES app.homes(id) ON DELETE CASCADE,
    short_ref TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('daily', 'extra', 'camera_dark')),
    scheduled_for TIMESTAMPTZ NOT NULL,
    status TEXT NOT NULL DEFAULT 'scheduled',
    prompted_at TIMESTAMPTZ,
    confirmed_at TIMESTAMPTZ,
    confirmed_via TEXT CHECK (confirmed_via IS NULL OR confirmed_via IN ('alexa', 'sms', 'app', 'voice')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_by_member_id UUID REFERENCES app.members(id) ON DELETE SET NULL,
    created_by_user_id UUID,
    created_by_role TEXT,
    created_by_is_person_at_home BOOLEAN,
    confirmed_by_member_id UUID REFERENCES app.members(id) ON DELETE SET NULL,
    confirmed_by_user_id UUID,
    confirmed_by_role TEXT,
    confirmed_by_is_person_at_home BOOLEAN,
    UNIQUE (home_id, short_ref),
    UNIQUE (home_id, kind, scheduled_for),
    CONSTRAINT ck_check_ins_created_actor_role CHECK (
        created_by_role IS NULL OR created_by_role IN ('holder', 'manager', 'circle_member')
    ),
    CONSTRAINT ck_check_ins_confirmed_actor_role CHECK (
        confirmed_by_role IS NULL OR confirmed_by_role IN ('holder', 'manager', 'circle_member')
    ),
    CONSTRAINT ck_check_ins_status CHECK (
        status IN ('scheduled', 'prompted', 'confirmed', 'missed', 'canceled', 'away', 'later_used')
    )
);
CREATE INDEX idx_check_ins_home_scheduled ON app.check_ins (home_id, scheduled_for);
CREATE TABLE app.emergencies (
    id UUID PRIMARY KEY,
    home_id UUID NOT NULL REFERENCES app.homes(id) ON DELETE CASCADE,
    short_ref TEXT NOT NULL,
    check_in_id UUID REFERENCES app.check_ins(id) ON DELETE SET NULL,
    reason TEXT NOT NULL CHECK (reason IN ('check_in_missed', 'check_in_help', 'camera_dark_no_answer')),
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'claimed', 'resolved', 'circle_unreached')),
    current_wave INT NOT NULL DEFAULT 1 CHECK (current_wave >= 1),
    claimed_by_member_id UUID REFERENCES app.members(id) ON DELETE SET NULL,
    opened_by_member_id UUID REFERENCES app.members(id) ON DELETE SET NULL,
    opened_by_user_id UUID,
    opened_by_role TEXT,
    opened_by_is_person_at_home BOOLEAN,
    claimed_by_user_id UUID,
    claimed_by_role TEXT,
    claimed_by_is_person_at_home BOOLEAN,
    claimed_at TIMESTAMPTZ,
    resolved_by_member_id UUID REFERENCES app.members(id) ON DELETE SET NULL,
    resolved_by_user_id UUID,
    resolved_by_role TEXT,
    resolved_by_is_person_at_home BOOLEAN,
    resolved_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (home_id, short_ref),
    CONSTRAINT ck_emergencies_opened_actor_role CHECK (
        opened_by_role IS NULL OR opened_by_role IN ('holder', 'manager', 'circle_member')
    ),
    CONSTRAINT ck_emergencies_claimed_actor_role CHECK (
        claimed_by_role IS NULL OR claimed_by_role IN ('holder', 'manager', 'circle_member')
    ),
    CONSTRAINT ck_emergencies_resolved_actor_role CHECK (
        resolved_by_role IS NULL OR resolved_by_role IN ('holder', 'manager', 'circle_member')
    )
);
CREATE INDEX idx_emergencies_home_status ON app.emergencies (home_id, status);
GRANT SELECT, INSERT, UPDATE, DELETE ON app.check_ins, app.emergencies TO suresight_rw;
ALTER TABLE app.deliveries
    ADD COLUMN ref_id UUID REFERENCES app.emergencies(id) ON DELETE CASCADE;
CREATE INDEX idx_deliveries_ref_id_sent ON app.deliveries (ref_id, sent_at) WHERE kind = 'emergency';
ALTER TABLE app.deliveries
    DROP CONSTRAINT deliveries_kind_check,
    DROP CONSTRAINT deliveries_channel_check,
    ADD CONSTRAINT deliveries_kind_check CHECK (kind IN (
        'check_in', 'emergency', 'watch', 'camera_check', 'nightly_sweep', 'storm_check',
        'message', 'confirmation', 'ring_link_lapsed', 'condition_alert'
    )),
    ADD CONSTRAINT deliveries_channel_check CHECK (channel IN ('text', 'push', 'email', 'alexa')),
    ADD CONSTRAINT deliveries_check
        CHECK ((kind = 'emergency' AND ref_id IS NOT NULL) OR (kind <> 'emergency' AND ref_id IS NULL));
ALTER TABLE app.pending_confirmations
    DROP CONSTRAINT pending_confirmations_channel_check,
    ADD CONSTRAINT pending_confirmations_channel_check CHECK (channel IN ('app', 'sms', 'alexa'));
CREATE TABLE app.slo_evaluations (
    id BIGSERIAL PRIMARY KEY,
    home_id UUID NOT NULL REFERENCES app.homes(id) ON DELETE CASCADE,
    sli_name TEXT NOT NULL CHECK (sli_name IN ('check_in_prompt', 'emergency_first_contact')),
    window_date DATE NOT NULL,
    subject_id UUID NOT NULL,
    outcome TEXT NOT NULL CHECK (outcome IN ('good', 'missing')),
    latency_seconds DOUBLE PRECISION CHECK (latency_seconds IS NULL OR latency_seconds >= 0),
    evaluated_at TIMESTAMPTZ NOT NULL,
    UNIQUE (home_id, sli_name, window_date, subject_id)
);
CREATE INDEX idx_slo_evaluations_window ON app.slo_evaluations (window_date, sli_name, outcome);
GRANT SELECT, INSERT ON app.slo_evaluations TO suresight_rw;
ALTER TABLE app.home_consents
    DROP CONSTRAINT ck_home_consents_purpose,
    DROP CONSTRAINT home_consents_channel_check,
    ADD CONSTRAINT ck_home_consents_purpose CHECK (purpose IN ('check_ins', 'look_in', 'virtual_sensors')),
    ADD CONSTRAINT home_consents_channel_check CHECK (channel IN ('app', 'sms', 'alexa'));
ALTER TABLE app.alexa_virtual_sensors
    DROP CONSTRAINT alexa_virtual_sensors_sensor_kind_check,
    ADD CONSTRAINT alexa_virtual_sensors_sensor_kind_check CHECK (sensor_kind IN (
        'camera_watching', 'camera_needs_light', 'all_cameras_watching',
        'package_waiting', 'check_in_trigger'
    ));
