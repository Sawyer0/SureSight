DO $$
BEGIN
    IF EXISTS (
        SELECT 1
          FROM app.pending_confirmations
         WHERE actor_is_person_at_home AND actor_role IN ('holder', 'manager')
    ) OR EXISTS (
        SELECT 1
          FROM app.change_log
         WHERE actor_is_person_at_home AND actor_role IN ('holder', 'manager')
    ) THEN
        RAISE EXCEPTION
            'Cannot downgrade audited resident status for holder or manager access without losing access context'
            USING ERRCODE = '23514';
    END IF;
END
$$;

DO $$
BEGIN
    IF EXISTS (
        SELECT 1
          FROM app.live_camera_sessions
         WHERE is_person_at_home AND role IN ('holder', 'manager')
    ) THEN
        RAISE EXCEPTION
            'Cannot downgrade live-camera resident status for holder or manager access without losing access context'
            USING ERRCODE = '23514';
    END IF;
END
$$;

ALTER TABLE app.live_camera_sessions
    DROP CONSTRAINT ck_live_camera_sessions_role;

UPDATE app.live_camera_sessions
   SET role = 'person_at_home'
 WHERE is_person_at_home AND role = 'circle_member';

ALTER TABLE app.live_camera_sessions
    DROP COLUMN is_person_at_home,
    ADD CONSTRAINT live_camera_sessions_role_check
        CHECK (role IN ('holder', 'manager', 'person_at_home', 'circle_member'));

ALTER TABLE app.change_log DROP CONSTRAINT ck_change_log_actor_role;
DROP TRIGGER trg_change_log_immutable ON app.change_log;

UPDATE app.change_log
   SET actor_role = 'person_at_home'
 WHERE actor_is_person_at_home AND actor_role = 'circle_member';

CREATE TRIGGER trg_change_log_immutable
    BEFORE UPDATE OR DELETE ON app.change_log
    FOR EACH ROW
    EXECUTE FUNCTION app.prevent_change_log_mutation();

ALTER TABLE app.change_log
    DROP COLUMN actor_is_person_at_home,
    DROP COLUMN actor_role;

ALTER TABLE app.home_consents
    DROP CONSTRAINT ck_home_consents_actor_role,
    DROP COLUMN actor_is_person_at_home,
    DROP COLUMN actor_role;

DROP TABLE app.direct_action_audit;

ALTER TABLE app.emergencies
    DROP CONSTRAINT ck_emergencies_opened_actor_role,
    DROP CONSTRAINT ck_emergencies_claimed_actor_role,
    DROP CONSTRAINT ck_emergencies_resolved_actor_role,
    DROP COLUMN opened_by_member_id,
    DROP COLUMN opened_by_user_id,
    DROP COLUMN opened_by_role,
    DROP COLUMN opened_by_is_person_at_home,
    DROP COLUMN claimed_by_user_id,
    DROP COLUMN claimed_by_role,
    DROP COLUMN claimed_by_is_person_at_home,
    DROP COLUMN resolved_by_user_id,
    DROP COLUMN resolved_by_role,
    DROP COLUMN resolved_by_is_person_at_home;

ALTER TABLE app.check_ins
    DROP CONSTRAINT ck_check_ins_created_actor_role,
    DROP CONSTRAINT ck_check_ins_confirmed_actor_role,
    DROP COLUMN created_by_member_id,
    DROP COLUMN created_by_user_id,
    DROP COLUMN created_by_role,
    DROP COLUMN created_by_is_person_at_home,
    DROP COLUMN confirmed_by_member_id,
    DROP COLUMN confirmed_by_user_id,
    DROP COLUMN confirmed_by_role,
    DROP COLUMN confirmed_by_is_person_at_home;

ALTER TABLE app.data_exports
    DROP CONSTRAINT ck_data_exports_requested_by_role,
    DROP COLUMN requested_by_role,
    DROP COLUMN requested_by_is_person_at_home;

ALTER TABLE app.watches
    DROP CONSTRAINT ck_watches_created_by_role,
    DROP COLUMN created_by_role,
    DROP COLUMN created_by_is_person_at_home;

DROP TABLE app.confirmation_responses;

ALTER TABLE app.pending_confirmations
    DROP CONSTRAINT ck_pending_confirmation_actor_snapshot,
    DROP CONSTRAINT ck_pending_confirmation_actor_role;

UPDATE app.pending_confirmations
   SET actor_role = 'person_at_home'
 WHERE actor_is_person_at_home AND actor_role = 'circle_member';

ALTER TABLE app.pending_confirmations
    DROP COLUMN actor_is_person_at_home,
    ADD CONSTRAINT ck_pending_confirmation_actor_role
        CHECK (actor_role IS NULL OR actor_role IN (
            'holder', 'manager', 'person_at_home', 'circle_member'
        )),
    ADD CONSTRAINT ck_pending_confirmation_actor_snapshot
        CHECK (status <> 'pending' OR (
            actor_user_id IS NOT NULL AND actor_role IS NOT NULL AND actor_can_look_in IS NOT NULL
        ));
