ALTER TABLE app.pending_confirmations
    ADD COLUMN actor_is_person_at_home BOOLEAN;

UPDATE app.pending_confirmations AS confirmation
   SET actor_is_person_at_home = CASE
           WHEN confirmation.actor_role IS NULL THEN NULL
           ELSE confirmation.actor_role = 'person_at_home'
       END,
       actor_role = CASE
           WHEN confirmation.actor_role = 'person_at_home' THEN 'circle_member'
           ELSE confirmation.actor_role
       END;

ALTER TABLE app.pending_confirmations
    DROP CONSTRAINT ck_pending_confirmation_actor_role,
    DROP CONSTRAINT ck_pending_confirmation_actor_snapshot;

ALTER TABLE app.pending_confirmations
    ADD CONSTRAINT ck_pending_confirmation_actor_role
        CHECK (actor_role IS NULL OR actor_role IN ('holder', 'manager', 'circle_member')),
    ADD CONSTRAINT ck_pending_confirmation_actor_snapshot
        CHECK (status <> 'pending' OR (
            actor_user_id IS NOT NULL
            AND actor_role IS NOT NULL
            AND actor_can_look_in IS NOT NULL
            AND actor_is_person_at_home IS NOT NULL
        ));

ALTER TABLE app.change_log
    ADD COLUMN actor_role TEXT,
    ADD COLUMN actor_is_person_at_home BOOLEAN;

DROP TRIGGER trg_change_log_immutable ON app.change_log;

UPDATE app.change_log AS change
   SET actor_role = confirmation.actor_role,
       actor_is_person_at_home = confirmation.actor_is_person_at_home
  FROM app.pending_confirmations AS confirmation
 WHERE confirmation.id = change.confirmation_id;

ALTER TABLE app.change_log
    ADD CONSTRAINT ck_change_log_actor_role
        CHECK (actor_role IS NULL OR actor_role IN ('holder', 'manager', 'circle_member'));

CREATE TRIGGER trg_change_log_immutable
    BEFORE UPDATE OR DELETE ON app.change_log
    FOR EACH ROW
    EXECUTE FUNCTION app.prevent_change_log_mutation();

ALTER TABLE app.home_consents
    ADD COLUMN actor_role TEXT,
    ADD COLUMN actor_is_person_at_home BOOLEAN;

ALTER TABLE app.home_consents
    ADD CONSTRAINT ck_home_consents_actor_role
        CHECK (actor_role IS NULL OR actor_role IN ('holder', 'manager', 'circle_member'));

CREATE TABLE app.direct_action_audit (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    home_id UUID NOT NULL,
    actor_member_id UUID NOT NULL,
    actor_user_id UUID NOT NULL,
    actor_role TEXT NOT NULL CHECK (actor_role IN ('holder', 'manager', 'circle_member')),
    actor_is_person_at_home BOOLEAN NOT NULL,
    action_type TEXT NOT NULL,
    detail JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_direct_action_audit_home_created
    ON app.direct_action_audit (home_id, created_at DESC);

CREATE TRIGGER trg_direct_action_audit_immutable
    BEFORE UPDATE OR DELETE ON app.direct_action_audit
    FOR EACH ROW
    EXECUTE FUNCTION app.prevent_change_log_mutation();

GRANT SELECT, INSERT ON app.direct_action_audit TO suresight_rw;
GRANT SELECT ON app.direct_action_audit TO suresight_ro;

ALTER TABLE app.check_ins
    ADD COLUMN created_by_member_id UUID REFERENCES app.members(id) ON DELETE SET NULL,
    ADD COLUMN created_by_user_id UUID,
    ADD COLUMN created_by_role TEXT,
    ADD COLUMN created_by_is_person_at_home BOOLEAN,
    ADD COLUMN confirmed_by_member_id UUID REFERENCES app.members(id) ON DELETE SET NULL,
    ADD COLUMN confirmed_by_user_id UUID,
    ADD COLUMN confirmed_by_role TEXT,
    ADD COLUMN confirmed_by_is_person_at_home BOOLEAN;

ALTER TABLE app.check_ins
    ADD CONSTRAINT ck_check_ins_created_actor_role
        CHECK (created_by_role IS NULL OR created_by_role IN ('holder', 'manager', 'circle_member')),
    ADD CONSTRAINT ck_check_ins_confirmed_actor_role
        CHECK (confirmed_by_role IS NULL OR confirmed_by_role IN ('holder', 'manager', 'circle_member'));

ALTER TABLE app.emergencies
    ADD COLUMN opened_by_member_id UUID REFERENCES app.members(id) ON DELETE SET NULL,
    ADD COLUMN opened_by_user_id UUID,
    ADD COLUMN opened_by_role TEXT,
    ADD COLUMN opened_by_is_person_at_home BOOLEAN,
    ADD COLUMN claimed_by_user_id UUID,
    ADD COLUMN claimed_by_role TEXT,
    ADD COLUMN claimed_by_is_person_at_home BOOLEAN,
    ADD COLUMN resolved_by_user_id UUID,
    ADD COLUMN resolved_by_role TEXT,
    ADD COLUMN resolved_by_is_person_at_home BOOLEAN;

ALTER TABLE app.emergencies
    ADD CONSTRAINT ck_emergencies_opened_actor_role
        CHECK (opened_by_role IS NULL OR opened_by_role IN ('holder', 'manager', 'circle_member')),
    ADD CONSTRAINT ck_emergencies_claimed_actor_role
        CHECK (claimed_by_role IS NULL OR claimed_by_role IN ('holder', 'manager', 'circle_member')),
    ADD CONSTRAINT ck_emergencies_resolved_actor_role
        CHECK (resolved_by_role IS NULL OR resolved_by_role IN ('holder', 'manager', 'circle_member'));

ALTER TABLE app.watches
    ADD COLUMN created_by_role TEXT,
    ADD COLUMN created_by_is_person_at_home BOOLEAN;

WITH watch_actor_context AS (
    SELECT watch.id,
           audit.actor_role,
           audit.actor_is_person_at_home
      FROM app.watches AS watch
      LEFT JOIN LATERAL (
          SELECT change.actor_role, change.actor_is_person_at_home
            FROM app.change_log AS change,
                 jsonb_array_elements(change.detail->'targets') AS target
           WHERE target->>'target' = 'watches'
             AND target->>'id' = watch.id::TEXT
           ORDER BY change.created_at DESC, change.id DESC
           LIMIT 1
      ) AS audit ON TRUE
)
UPDATE app.watches AS watch
   SET created_by_role = context.actor_role,
       created_by_is_person_at_home = context.actor_is_person_at_home
  FROM watch_actor_context AS context
 WHERE context.id = watch.id;

ALTER TABLE app.watches
    ADD CONSTRAINT ck_watches_created_by_role
        CHECK (created_by_role IS NULL OR created_by_role IN ('holder', 'manager', 'circle_member'));

ALTER TABLE app.data_exports
    ADD COLUMN requested_by_role TEXT,
    ADD COLUMN requested_by_is_person_at_home BOOLEAN;

UPDATE app.data_exports AS export
   SET requested_by_role = confirmation.actor_role,
       requested_by_is_person_at_home = confirmation.actor_is_person_at_home
  FROM app.pending_confirmations AS confirmation
 WHERE confirmation.id = export.confirmation_id;

ALTER TABLE app.data_exports
    ADD CONSTRAINT ck_data_exports_requested_by_role
        CHECK (requested_by_role IS NULL OR requested_by_role IN ('holder', 'manager', 'circle_member'));

CREATE TABLE app.confirmation_responses (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    confirmation_id UUID NOT NULL,
    member_id UUID NOT NULL,
    user_id UUID,
    actor_role TEXT,
    actor_is_person_at_home BOOLEAN,
    action TEXT NOT NULL CHECK (action IN ('approved', 'declined')),
    created_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT uq_confirmation_responses_member_action
        UNIQUE (confirmation_id, member_id, action),
    CONSTRAINT ck_confirmation_responses_actor_role
        CHECK (actor_role IS NULL OR actor_role IN ('holder', 'manager', 'circle_member'))
);

INSERT INTO app.confirmation_responses (
    confirmation_id, member_id, user_id, actor_role, actor_is_person_at_home,
    action, created_at
)
SELECT confirmation.id, approver.member_id, NULL, NULL, NULL,
       'approved', confirmation.updated_at
  FROM app.pending_confirmations AS confirmation
 CROSS JOIN LATERAL unnest(confirmation.approved_by_ids) AS approver(member_id)
ON CONFLICT (confirmation_id, member_id, action) DO NOTHING;

INSERT INTO app.confirmation_responses (
    confirmation_id, member_id, user_id, actor_role, actor_is_person_at_home,
    action, created_at
)
SELECT confirmation.id, confirmation.declined_by_member_id, NULL, NULL, NULL,
       'declined', confirmation.updated_at
  FROM app.pending_confirmations AS confirmation
 WHERE confirmation.declined_by_member_id IS NOT NULL
ON CONFLICT (confirmation_id, member_id, action) DO NOTHING;

CREATE INDEX idx_confirmation_responses_confirmation
    ON app.confirmation_responses (confirmation_id, created_at, id);

CREATE TRIGGER trg_confirmation_responses_immutable
    BEFORE UPDATE OR DELETE ON app.confirmation_responses
    FOR EACH ROW
    EXECUTE FUNCTION app.prevent_change_log_mutation();

GRANT SELECT, INSERT ON app.confirmation_responses TO suresight_rw;
GRANT SELECT ON app.confirmation_responses TO suresight_ro;

ALTER TABLE app.live_camera_sessions
    ADD COLUMN is_person_at_home BOOLEAN;

UPDATE app.live_camera_sessions
   SET is_person_at_home = (role = 'person_at_home'),
       role = CASE WHEN role = 'person_at_home' THEN 'circle_member' ELSE role END;

ALTER TABLE app.live_camera_sessions
    DROP CONSTRAINT live_camera_sessions_role_check,
    ALTER COLUMN is_person_at_home SET NOT NULL,
    ADD CONSTRAINT ck_live_camera_sessions_role
        CHECK (role IN ('holder', 'manager', 'circle_member'));
