-- =============================================================================
-- SureSight V1 — Canonical PostgreSQL Schema Contract
-- =============================================================================
-- Target: PostgreSQL 16+ (Neon Postgres direct connection for migrations)
-- Authoritative DDL reference for `001_stage1_core.py` (15 `app` tables)
-- and `002_unclaimed_ring_tokens.py` (`app.unclaimed_ring_tokens`).
--
-- Rules:
--   - All timestamps are UTC TIMESTAMPTZ.
--   - `now()` is permitted ONLY in column DEFAULT clauses, never in app SQL.
--   - `langgraph` schema is managed separately by `AsyncPostgresSaver.setup()`
--     under `langgraph_rw`.
-- =============================================================================

CREATE SCHEMA IF NOT EXISTS app;

-- -----------------------------------------------------------------------------
-- 1. app.users — Persistent auth identity anchor
-- -----------------------------------------------------------------------------
CREATE TABLE app.users (
    id              UUID PRIMARY KEY,
    email           TEXT UNIQUE,
    phone_e164      TEXT UNIQUE,
    display_name    TEXT NOT NULL DEFAULT '',
    auth_subject    TEXT UNIQUE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- -----------------------------------------------------------------------------
-- 2. app.homes — Single-owner home configuration, billing, and safety state
-- -----------------------------------------------------------------------------
CREATE TABLE app.homes (
    id                      UUID PRIMARY KEY,
    holder_user_id          UUID NOT NULL REFERENCES app.users(id) ON DELETE RESTRICT,
    name                    TEXT NOT NULL,
    timezone                TEXT NOT NULL DEFAULT 'America/New_York',
    zip_code                TEXT,
    subscription_status     TEXT NOT NULL DEFAULT 'trialing'
                            CHECK (subscription_status IN ('trialing', 'active', 'lapsed', 'canceled')),
    trial_ends_at           TIMESTAMPTZ,
    media_sharing_enabled   BOOLEAN NOT NULL DEFAULT FALSE,
    look_in_paused          BOOLEAN NOT NULL DEFAULT FALSE,
    away_until              TIMESTAMPTZ,
    checkin_time_local      TIME NOT NULL DEFAULT TIME '09:00:00',
    checkin_wait_minutes    INT NOT NULL DEFAULT 30 CHECK (checkin_wait_minutes BETWEEN 5 AND 240),
    nightly_sweep_enabled   BOOLEAN NOT NULL DEFAULT FALSE,
    nightly_sweep_time_local TIME NOT NULL DEFAULT TIME '22:00:00',
    storm_check_enabled     BOOLEAN NOT NULL DEFAULT FALSE,
    last_storm_check_at     TIMESTAMPTZ,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_homes_holder_user_id ON app.homes (holder_user_id);

-- -----------------------------------------------------------------------------
-- 3. app.ring_links — One-way Ring OAuth link & encrypted token state
-- -----------------------------------------------------------------------------
CREATE TABLE app.ring_links (
    id                  UUID PRIMARY KEY,
    home_id             UUID NOT NULL UNIQUE REFERENCES app.homes(id) ON DELETE CASCADE,
    ring_account_id     TEXT NOT NULL,
    ring_location_id    TEXT NOT NULL UNIQUE,
    status              TEXT NOT NULL DEFAULT 'active'
                        CHECK (status IN ('active', 'broken', 'unlinked')),
    access_token_enc    BYTEA,
    refresh_token_enc   BYTEA,
    key_version         SMALLINT NOT NULL DEFAULT 1,
    access_expires_at   TIMESTAMPTZ,
    last_refreshed_at   TIMESTAMPTZ,
    last_error          TEXT,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_ring_links_ring_account_id ON app.ring_links (ring_account_id);

-- -----------------------------------------------------------------------------
-- 4. app.members — Circle roster, roles, look-in ACL, and notification prefs
-- -----------------------------------------------------------------------------
CREATE TABLE app.members (
    id                  UUID PRIMARY KEY,
    home_id             UUID NOT NULL REFERENCES app.homes(id) ON DELETE CASCADE,
    user_id             UUID REFERENCES app.users(id) ON DELETE SET NULL,
    short_ref           TEXT NOT NULL,
    display_name        TEXT NOT NULL,
    role                TEXT NOT NULL
                        CHECK (role IN ('holder', 'manager', 'person_at_home', 'circle_member')),
    invite_status       TEXT NOT NULL DEFAULT 'pending'
                        CHECK (invite_status IN ('pending', 'accepted', 'revoked')),
    can_look_in         BOOLEAN NOT NULL DEFAULT FALSE,
    escalation_rank     INT CHECK (escalation_rank IS NULL OR escalation_rank >= 1),
    gets                TEXT[] NOT NULL DEFAULT ARRAY['emergencies']::TEXT[],
    channels            TEXT[] NOT NULL DEFAULT ARRAY['push', 'email']::TEXT[],
    quiet_hours         JSONB,
    alexa_account_id    TEXT UNIQUE,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (home_id, short_ref)
);

CREATE INDEX idx_members_home_user ON app.members (home_id, user_id);
CREATE INDEX idx_members_home_escalation ON app.members (home_id, escalation_rank)
    WHERE invite_status = 'accepted' AND escalation_rank IS NOT NULL;

-- -----------------------------------------------------------------------------
-- 5. app.devices — Ring cameras (sensors filtered out on discovery)
-- -----------------------------------------------------------------------------
CREATE TABLE app.devices (
    id                      UUID PRIMARY KEY,
    home_id                 UUID NOT NULL REFERENCES app.homes(id) ON DELETE CASCADE,
    ring_device_id          TEXT NOT NULL,
    short_ref               TEXT NOT NULL,
    name                    TEXT NOT NULL,
    power_source            TEXT NOT NULL DEFAULT 'battery'
                            CHECK (power_source IN ('battery', 'wired', 'unknown')),
    encryption_mode         TEXT NOT NULL DEFAULT 'none'
                            CHECK (encryption_mode IN ('none', 'take', 'e2ee')),
    checks_enabled          BOOLEAN NOT NULL DEFAULT TRUE,
    is_online               BOOLEAN NOT NULL DEFAULT TRUE,
    battery_pct             SMALLINT CHECK (battery_pct IS NULL OR (battery_pct BETWEEN 0 AND 100)),
    lens_strikes            SMALLINT NOT NULL DEFAULT 0 CHECK (lens_strikes >= 0),
    day_baseline_sig        JSONB,
    night_baseline_sig      JSONB,
    last_seen_at            TIMESTAMPTZ,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (home_id, short_ref),
    UNIQUE (home_id, ring_device_id)
);

-- -----------------------------------------------------------------------------
-- 6. app.home_ref_counters — Atomic per-home short_ref generator
-- -----------------------------------------------------------------------------
CREATE TABLE app.home_ref_counters (
    home_id         UUID NOT NULL REFERENCES app.homes(id) ON DELETE CASCADE,
    entity_kind     TEXT NOT NULL
                    CHECK (entity_kind IN ('member', 'device', 'change', 'check_in', 'emergency')),
    next_val        INT NOT NULL DEFAULT 1 CHECK (next_val >= 1),
    PRIMARY KEY (home_id, entity_kind)
);

-- -----------------------------------------------------------------------------
-- 7. app.ring_webhook_events — Raw-verified Ring webhook inbox (deduped)
-- -----------------------------------------------------------------------------
CREATE TABLE app.ring_webhook_events (
    id              UUID PRIMARY KEY,
    dedupe_key      TEXT NOT NULL UNIQUE,
    event_type      TEXT NOT NULL,
    ring_account_id TEXT,
    payload         JSONB NOT NULL,
    received_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    processed_at    TIMESTAMPTZ
);

-- -----------------------------------------------------------------------------
-- 8. app.pending_confirmations — Server-owned explicit human approval state
-- -----------------------------------------------------------------------------
CREATE TABLE app.pending_confirmations (
    id                      UUID PRIMARY KEY,
    home_id                 UUID NOT NULL REFERENCES app.homes(id) ON DELETE CASCADE,
    actor_member_id         UUID NOT NULL REFERENCES app.members(id) ON DELETE CASCADE,
    elicitation_id          TEXT NOT NULL UNIQUE,
    langgraph_thread_id     TEXT,
    approval_mode           TEXT NOT NULL
                            CHECK (approval_mode IN ('caller_only', 'multi_party')),
    channel                 TEXT NOT NULL DEFAULT 'app'
                            CHECK (channel IN ('app', 'sms', 'alexa')),
    required_approver_ids   UUID[] NOT NULL,
    approved_by_ids         UUID[] NOT NULL DEFAULT ARRAY[]::UUID[],
    declined_by_member_id   UUID REFERENCES app.members(id) ON DELETE SET NULL,
    changes                 JSONB NOT NULL,
    batch_hash              TEXT NOT NULL,
    status                  TEXT NOT NULL DEFAULT 'pending'
                            CHECK (status IN ('pending', 'approved', 'declined', 'expired', 'superseded', 'applied')),
    expires_at              TIMESTAMPTZ NOT NULL,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX idx_pending_confirmations_dedupe
    ON app.pending_confirmations (home_id, actor_member_id, batch_hash)
    WHERE status = 'pending';

CREATE INDEX idx_pending_confirmations_expires
    ON app.pending_confirmations (expires_at)
    WHERE status = 'pending';

-- -----------------------------------------------------------------------------
-- 9. app.change_log — Immutable batched change audit & undo source of truth
-- -----------------------------------------------------------------------------
CREATE TABLE app.change_log (
    id                  UUID PRIMARY KEY,
    home_id             UUID NOT NULL REFERENCES app.homes(id) ON DELETE CASCADE,
    short_ref           TEXT NOT NULL,
    confirmation_id     UUID NOT NULL REFERENCES app.pending_confirmations(id) ON DELETE CASCADE,
    actor_member_id     UUID NOT NULL REFERENCES app.members(id) ON DELETE CASCADE,
    change_type         TEXT NOT NULL,
    detail              JSONB NOT NULL DEFAULT '{}'::jsonb,
    reversed_by_id      UUID REFERENCES app.change_log(id) ON DELETE SET NULL,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (home_id, short_ref),
    UNIQUE (confirmation_id, change_type)
);

CREATE OR REPLACE FUNCTION app.prevent_change_log_mutation()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
BEGIN
    -- Permit DELETE only when executed by the schema owner (`suresight_migrator`)
    -- via ON DELETE CASCADE after the parent `app.homes` row has been deleted
    -- (e.g., from `app.purge_home_account(UUID)`). Client-settable GUCs are
    -- never trusted, and `suresight_rw` cannot bypass this check.
    IF TG_OP = 'DELETE'
       AND current_user = 'suresight_migrator'
       AND NOT EXISTS (SELECT 1 FROM app.homes WHERE id = OLD.home_id) THEN
        RETURN OLD;
    END IF;
    RAISE EXCEPTION 'app.change_log is immutable (% not permitted)', TG_OP;
END;
$$;

-- Account-purge entry point for `DELETE /account`: runs as `suresight_migrator`
-- (`SECURITY DEFINER`) so child-first `worker_jobs` cleanup and `app.homes`
-- cascade deletion succeed while `app.change_log` remains immutable to `suresight_rw`.
-- Authorization & least-privilege:
--   - `suresight_account_purge` is provisioned in Stage 1 role bootstrap (`tasks.md` 1.2)
--     before this DDL runs and is used exclusively by `services/api` `DELETE /account`.
--   - `suresight_rw` is NOT granted EXECUTE.
--   - Requires a `status = 'approved'` `app.pending_confirmations` row (`p_confirmation_id`)
--     authored by an active `role = 'holder'` member of `p_home_id` with
--     `changes @> '[{"type": "delete_all_data"}]'::jsonb`, so even `suresight_account_purge`
--     cannot purge a home without a persisted, holder-approved confirmation row.
CREATE OR REPLACE FUNCTION app.purge_home_account(
    p_home_id UUID,
    p_confirmation_id UUID
)
RETURNS VOID
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = app, pg_temp
AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM app.pending_confirmations pc
        JOIN app.members m ON m.id = pc.actor_member_id
        WHERE pc.id = p_confirmation_id
          AND pc.home_id = p_home_id
          AND pc.status = 'approved'
          AND pc.changes @> '[{"type": "delete_all_data"}]'::jsonb
          AND m.home_id = p_home_id
          AND m.role = 'holder'
          AND m.invite_status = 'accepted'
          AND m.user_id = ANY (
              SELECT u_m.user_id
              FROM app.members u_m
              WHERE u_m.id = ANY (pc.approved_by_ids)
          )
    ) THEN
        RAISE EXCEPTION 'Unauthorized purge: missing approved holder delete_all_data confirmation (% / %)',
            p_home_id, p_confirmation_id;
    END IF;

    DELETE FROM app.worker_jobs
    WHERE home_id = p_home_id AND parent_job_id IS NOT NULL;

    DELETE FROM app.worker_jobs
    WHERE home_id = p_home_id AND parent_job_id IS NULL;

    DELETE FROM app.homes
    WHERE id = p_home_id;
END;
$$;

REVOKE ALL ON FUNCTION app.purge_home_account(UUID, UUID) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.purge_home_account(UUID, UUID) TO suresight_account_purge;

CREATE TRIGGER trg_change_log_immutable
    BEFORE UPDATE OR DELETE ON app.change_log
    FOR EACH ROW
    EXECUTE FUNCTION app.prevent_change_log_mutation();

-- -----------------------------------------------------------------------------
-- 10. app.check_ins — Daily, extra, and camera_dark check-ins
-- -----------------------------------------------------------------------------
CREATE TABLE app.check_ins (
    id              UUID PRIMARY KEY,
    home_id         UUID NOT NULL REFERENCES app.homes(id) ON DELETE CASCADE,
    short_ref       TEXT NOT NULL,
    kind            TEXT NOT NULL CHECK (kind IN ('daily', 'extra', 'camera_dark')),
    scheduled_for   TIMESTAMPTZ NOT NULL,
    status          TEXT NOT NULL DEFAULT 'scheduled'
                    CHECK (status IN ('scheduled', 'prompted', 'confirmed', 'missed', 'canceled')),
    prompted_at     TIMESTAMPTZ,
    confirmed_at    TIMESTAMPTZ,
    confirmed_via   TEXT CHECK (confirmed_via IS NULL OR confirmed_via IN ('alexa', 'sms', 'app', 'voice')),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (home_id, short_ref),
    UNIQUE (home_id, kind, scheduled_for)
);

CREATE INDEX idx_check_ins_home_scheduled ON app.check_ins (home_id, scheduled_for);

-- -----------------------------------------------------------------------------
-- 11. app.emergencies — Ranked circle escalations
-- -----------------------------------------------------------------------------
CREATE TABLE app.emergencies (
    id                      UUID PRIMARY KEY,
    home_id                 UUID NOT NULL REFERENCES app.homes(id) ON DELETE CASCADE,
    short_ref               TEXT NOT NULL,
    check_in_id             UUID REFERENCES app.check_ins(id) ON DELETE SET NULL,
    reason                  TEXT NOT NULL
                            CHECK (reason IN ('check_in_missed', 'check_in_help', 'camera_dark_no_answer')),
    status                  TEXT NOT NULL DEFAULT 'open'
                            CHECK (status IN ('open', 'claimed', 'resolved', 'circle_unreached')),
    current_wave            INT NOT NULL DEFAULT 1 CHECK (current_wave >= 1),
    claimed_by_member_id    UUID REFERENCES app.members(id) ON DELETE SET NULL,
    claimed_at              TIMESTAMPTZ,
    resolved_by_member_id   UUID REFERENCES app.members(id) ON DELETE SET NULL,
    resolved_at             TIMESTAMPTZ,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (home_id, short_ref)
);

CREATE INDEX idx_emergencies_home_status ON app.emergencies (home_id, status);

-- -----------------------------------------------------------------------------
-- 12. app.watches — Recurring camera questions with normalized crop & baseline
-- -----------------------------------------------------------------------------
CREATE TABLE app.watches (
    id                  UUID PRIMARY KEY,
    home_id             UUID NOT NULL REFERENCES app.homes(id) ON DELETE CASCADE,
    device_id           UUID NOT NULL REFERENCES app.devices(id) ON DELETE CASCADE,
    created_by_member_id UUID NOT NULL REFERENCES app.members(id) ON DELETE CASCADE,
    question            TEXT NOT NULL,
    crop_bbox           JSONB,
    last_crop_digest    TEXT,
    one_time            BOOLEAN NOT NULL DEFAULT FALSE,
    status              TEXT NOT NULL DEFAULT 'active'
                        CHECK (status IN ('active', 'paused', 'completed', 'expired', 'canceled')),
    expires_at          TIMESTAMPTZ NOT NULL,
    last_checked_at     TIMESTAMPTZ,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_watches_home_status ON app.watches (home_id, status);

-- -----------------------------------------------------------------------------
-- 13. app.worker_jobs — Durable queue, timers, and fan-out/fan-in jobs
-- -----------------------------------------------------------------------------
CREATE TABLE app.worker_jobs (
    id                  BIGSERIAL PRIMARY KEY,
    home_id             UUID REFERENCES app.homes(id) ON DELETE CASCADE,
    kind                TEXT NOT NULL
                        CHECK (kind IN (
                            'check_in_due',
                            'check_in_missed',
                            'emergency_wave',
                            'confirmation_resume',
                            'camera_look',
                            'nightly_sweep',
                            'sweep_aggregate',
                            'storm_check',
                            'watch',
                            'ring_webhook_followup',
                            'ring_link_lapsed',
                            'change_applied'
                        )),
    status              TEXT NOT NULL DEFAULT 'queued'
                        CHECK (status IN ('queued', 'running', 'completed', 'failed', 'skipped', 'dead')),
    payload             JSONB NOT NULL DEFAULT '{}'::jsonb,
    result              JSONB,
    run_at              TIMESTAMPTZ NOT NULL,
    attempts            INT NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    max_attempts        INT NOT NULL DEFAULT 3 CHECK (max_attempts >= 1),
    locked_by           TEXT,
    lease_until         TIMESTAMPTZ,
    parent_job_id       BIGINT REFERENCES app.worker_jobs(id) ON DELETE RESTRICT,
    pending_children    INT NOT NULL DEFAULT 0 CHECK (pending_children >= 0),
    idempotency_key     TEXT UNIQUE,
    request_id          TEXT NOT NULL,
    last_error          TEXT,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_worker_jobs_claimable
    ON app.worker_jobs (run_at, id)
    WHERE status IN ('queued', 'running');

CREATE INDEX idx_worker_jobs_kind_status_run
    ON app.worker_jobs (kind, status, run_at);

CREATE INDEX idx_worker_jobs_parent_job_id
    ON app.worker_jobs (parent_job_id)
    WHERE parent_job_id IS NOT NULL;

-- -----------------------------------------------------------------------------
-- 14. app.usage_counters — Atomic rate-limit counters
-- -----------------------------------------------------------------------------
CREATE TABLE app.usage_counters (
    home_id         UUID NOT NULL REFERENCES app.homes(id) ON DELETE CASCADE,
    member_id       UUID NOT NULL REFERENCES app.members(id) ON DELETE CASCADE,
    kind            TEXT NOT NULL
                    CHECK (kind IN ('extra_check_in', 'invite_link', 'camera_check', 'battery_watch')),
    window_start    TIMESTAMPTZ NOT NULL,
    count           INT NOT NULL DEFAULT 0 CHECK (count >= 0),
    PRIMARY KEY (home_id, member_id, kind, window_start)
);

-- -----------------------------------------------------------------------------
-- 15. app.deliveries — Outbound delivery audit and idempotency
-- -----------------------------------------------------------------------------
CREATE TABLE app.deliveries (
    id                  UUID PRIMARY KEY,
    home_id             UUID NOT NULL REFERENCES app.homes(id) ON DELETE CASCADE,
    member_id           UUID NOT NULL REFERENCES app.members(id) ON DELETE CASCADE,
    kind                TEXT NOT NULL
                        CHECK (kind IN ('check_in', 'emergency', 'watch', 'nightly_sweep', 'storm_check', 'message', 'confirmation', 'ring_link_lapsed')),
    ref_id              UUID REFERENCES app.emergencies(id) ON DELETE CASCADE,
    request_id          TEXT NOT NULL,
    dedupe_key          TEXT NOT NULL UNIQUE,
    channel             TEXT NOT NULL CHECK (channel IN ('text', 'push', 'email', 'alexa')),
    provider_message_id TEXT,
    status              TEXT NOT NULL CHECK (status IN ('sending', 'sent', 'failed')),
    attempts            INT NOT NULL DEFAULT 1 CHECK (attempts >= 1),
    last_error          TEXT,
    sent_at             TIMESTAMPTZ,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK ((kind = 'emergency' AND ref_id IS NOT NULL) OR (kind <> 'emergency' AND ref_id IS NULL))
);

CREATE INDEX idx_deliveries_sending_created
    ON app.deliveries (created_at)
    WHERE status = 'sending';

CREATE INDEX idx_deliveries_ref_id_sent
    ON app.deliveries (ref_id, sent_at)
    WHERE kind = 'emergency';

-- =============================================================================
