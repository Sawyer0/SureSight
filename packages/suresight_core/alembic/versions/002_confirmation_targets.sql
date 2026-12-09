-- Additive V1 change targets. Existing columns remain available for rolling deploys.
CREATE FUNCTION app.array_items_unique(items ANYARRAY)
RETURNS BOOLEAN
LANGUAGE SQL
IMMUTABLE
STRICT
PARALLEL SAFE
AS $$
    SELECT cardinality(items) = count(DISTINCT item)::INT
    FROM unnest(items) AS entry(item)
$$;

ALTER TABLE app.homes
    ADD COLUMN checkin_days SMALLINT[] NOT NULL DEFAULT ARRAY[1, 2, 3, 4, 5, 6, 7]::SMALLINT[],
    ADD COLUMN checkin_channel TEXT NOT NULL DEFAULT 'alexa',
    ADD COLUMN media_photos_enabled BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN media_clips_enabled BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN away_note TEXT,
    ADD COLUMN nightly_sweep_notify_member_ids UUID[] NOT NULL DEFAULT ARRAY[]::UUID[],
    ADD COLUMN storm_check_notify_member_ids UUID[] NOT NULL DEFAULT ARRAY[]::UUID[],
    ADD CONSTRAINT ck_homes_checkin_days
        CHECK (cardinality(checkin_days) BETWEEN 1 AND 7
            AND checkin_days <@ ARRAY[1, 2, 3, 4, 5, 6, 7]::SMALLINT[]
            AND app.array_items_unique(checkin_days)),
    ADD CONSTRAINT ck_homes_checkin_channel
        CHECK (checkin_channel IN ('alexa', 'text', 'push', 'email'));

UPDATE app.homes
SET media_photos_enabled = media_sharing_enabled,
    media_clips_enabled = media_sharing_enabled;

ALTER TABLE app.pending_confirmations
    ADD COLUMN actor_user_id UUID,
    ADD COLUMN actor_role TEXT,
    ADD COLUMN actor_can_look_in BOOLEAN;

UPDATE app.pending_confirmations AS confirmation
SET actor_user_id = member.user_id,
    actor_role = member.role,
    actor_can_look_in = member.can_look_in
FROM app.members AS member
WHERE confirmation.status = 'pending'
  AND confirmation.actor_member_id = member.id;

ALTER TABLE app.pending_confirmations
    ADD CONSTRAINT ck_pending_confirmation_actor_role
        CHECK (actor_role IS NULL OR actor_role IN (
            'holder', 'manager', 'person_at_home', 'circle_member'
        )),
    ADD CONSTRAINT ck_pending_confirmation_actor_snapshot
        CHECK (status <> 'pending' OR (
            actor_user_id IS NOT NULL AND actor_role IS NOT NULL AND actor_can_look_in IS NOT NULL
        ));

ALTER TABLE app.watches
    ADD COLUMN at_times TIME[],
    ADD COLUMN every_minutes INT,
    ADD COLUMN notify_member_ids UUID[] NOT NULL DEFAULT ARRAY[]::UUID[],
    ADD CONSTRAINT ck_watches_schedule
        CHECK (NOT (at_times IS NOT NULL AND every_minutes IS NOT NULL)
            AND (at_times IS NULL OR cardinality(at_times) > 0)
            AND (at_times IS NULL OR app.array_items_unique(at_times))
            AND (every_minutes IS NULL OR every_minutes BETWEEN 1 AND 240));

ALTER TABLE app.members
    ADD CONSTRAINT uq_members_home_id UNIQUE (home_id, id);

CREATE TABLE app.member_invitations (
    id              UUID PRIMARY KEY,
    home_id         UUID NOT NULL REFERENCES app.homes(id) ON DELETE CASCADE,
    member_id       UUID NOT NULL,
    contact         TEXT NOT NULL CHECK (length(btrim(contact)) > 0),
    token_hash      TEXT NOT NULL UNIQUE CHECK (length(token_hash) > 0),
    status          TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'accepted', 'revoked', 'expired')),
    expires_at      TIMESTAMPTZ NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    FOREIGN KEY (home_id, member_id)
        REFERENCES app.members(home_id, id) ON DELETE CASCADE
);

CREATE UNIQUE INDEX idx_member_invitations_one_pending_member
    ON app.member_invitations (member_id)
    WHERE status = 'pending';

CREATE INDEX idx_member_invitations_expiry
    ON app.member_invitations (expires_at)
    WHERE status = 'pending';

CREATE TABLE app.data_exports (
    id                      UUID PRIMARY KEY,
    home_id                 UUID NOT NULL REFERENCES app.homes(id) ON DELETE CASCADE,
    requested_by_member_id  UUID NOT NULL,
    confirmation_id         UUID NOT NULL UNIQUE
                            REFERENCES app.pending_confirmations(id) ON DELETE CASCADE,
    status                  TEXT NOT NULL DEFAULT 'pending'
                            CHECK (status IN ('pending', 'processing', 'completed', 'failed', 'expired')),
    object_key              TEXT,
    expires_at              TIMESTAMPTZ,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    FOREIGN KEY (home_id, requested_by_member_id)
        REFERENCES app.members(home_id, id) ON DELETE CASCADE
);

CREATE INDEX idx_data_exports_home_created
    ON app.data_exports (home_id, created_at DESC);

ALTER TABLE app.change_log
    ADD COLUMN reverses_change_id UUID REFERENCES app.change_log(id) ON DELETE RESTRICT;

CREATE UNIQUE INDEX idx_change_log_one_reversal
    ON app.change_log (reverses_change_id)
    WHERE reverses_change_id IS NOT NULL;

CREATE OR REPLACE FUNCTION app.validate_home_notification_members()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = app, pg_temp
AS $$
DECLARE
    row_data JSONB;
    target_home_id UUID;
    member_id_value UUID;
    column_name TEXT;
BEGIN
    row_data := to_jsonb(NEW);
    target_home_id := COALESCE((row_data ->> 'home_id')::UUID, (row_data ->> 'id')::UUID);
    FOREACH column_name IN ARRAY TG_ARGV LOOP
        FOR member_id_value IN
            SELECT notification_member_id::UUID
            FROM jsonb_array_elements_text(
                COALESCE(row_data -> column_name, '[]'::JSONB)
            ) AS item(notification_member_id)
        LOOP
            IF NOT EXISTS (
                SELECT 1 FROM app.members
                WHERE id = member_id_value AND home_id = target_home_id
            ) THEN
                RAISE EXCEPTION '% contains a member outside home %', column_name, target_home_id
                    USING ERRCODE = '23514', CONSTRAINT = 'ck_notification_members_same_home';
            END IF;
        END LOOP;
    END LOOP;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_homes_notification_members_same_home
    BEFORE INSERT OR UPDATE OF nightly_sweep_notify_member_ids, storm_check_notify_member_ids
    ON app.homes
    FOR EACH ROW
    EXECUTE FUNCTION app.validate_home_notification_members(
        'nightly_sweep_notify_member_ids', 'storm_check_notify_member_ids'
    );

CREATE TRIGGER trg_watches_notification_members_same_home
    BEFORE INSERT OR UPDATE OF notify_member_ids
    ON app.watches
    FOR EACH ROW
    EXECUTE FUNCTION app.validate_home_notification_members('notify_member_ids');

CREATE OR REPLACE FUNCTION app.prevent_notification_member_detach()
RETURNS TRIGGER
LANGUAGE plpgsql
SET search_path = app, pg_temp
AS $$
BEGIN
    IF TG_OP = 'UPDATE' AND NEW.home_id IS NOT DISTINCT FROM OLD.home_id THEN
        RETURN NEW;
    END IF;

    -- A home purge deletes its children after the parent row is no longer visible.
    -- Permit that FK cascade; direct member deletion/reassignment remains guarded.
    IF NOT EXISTS (SELECT 1 FROM app.homes WHERE id = OLD.home_id) THEN
        IF TG_OP = 'DELETE' THEN
            RETURN OLD;
        END IF;
        RETURN NEW;
    END IF;

    IF EXISTS (
        SELECT 1
        FROM app.homes
        WHERE id = OLD.home_id
          AND (
              OLD.id = ANY(nightly_sweep_notify_member_ids)
              OR OLD.id = ANY(storm_check_notify_member_ids)
          )
    ) OR EXISTS (
        SELECT 1 FROM app.watches
        WHERE home_id = OLD.home_id AND OLD.id = ANY(notify_member_ids)
    ) THEN
        RAISE EXCEPTION 'member % is referenced by notification settings', OLD.id
            USING ERRCODE = '23514', CONSTRAINT = 'ck_notification_member_reference';
    END IF;

    IF TG_OP = 'DELETE' THEN
        RETURN OLD;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_members_notification_reference_guard
    BEFORE DELETE OR UPDATE OF home_id ON app.members
    FOR EACH ROW
    EXECUTE FUNCTION app.prevent_notification_member_detach();

ALTER TABLE app.worker_jobs DROP CONSTRAINT worker_jobs_kind_check;
ALTER TABLE app.worker_jobs ADD CONSTRAINT ck_worker_jobs_kind
    CHECK (kind IN (
        'check_in_due', 'check_in_missed', 'emergency_wave', 'confirmation_resume',
        'camera_look', 'nightly_sweep', 'sweep_aggregate', 'storm_check', 'watch',
        'ring_webhook_followup', 'ring_link_lapsed', 'change_applied',
        'member_invitation', 'data_export', 'ring_account_unlink', 'change_expired'
    ));
