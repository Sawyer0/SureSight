ALTER TABLE app.worker_jobs DROP CONSTRAINT ck_worker_jobs_kind;
ALTER TABLE app.worker_jobs ADD CONSTRAINT worker_jobs_kind_check
    CHECK (kind IN (
        'check_in_due', 'check_in_missed', 'emergency_wave', 'confirmation_resume',
        'camera_look', 'nightly_sweep', 'sweep_aggregate', 'storm_check', 'watch',
        'ring_webhook_followup', 'ring_link_lapsed', 'change_applied'
    ));

ALTER TABLE app.pending_confirmations
    DROP CONSTRAINT ck_pending_confirmation_actor_snapshot,
    DROP CONSTRAINT ck_pending_confirmation_actor_role,
    DROP COLUMN actor_can_look_in,
    DROP COLUMN actor_role,
    DROP COLUMN actor_user_id;

DROP TRIGGER trg_watches_notification_members_same_home ON app.watches;
DROP TRIGGER trg_homes_notification_members_same_home ON app.homes;
DROP TRIGGER trg_members_notification_reference_guard ON app.members;
DROP FUNCTION app.prevent_notification_member_detach();
DROP FUNCTION app.validate_home_notification_members();

DROP INDEX app.idx_change_log_one_reversal;
ALTER TABLE app.change_log DROP COLUMN reverses_change_id;

DROP INDEX app.idx_data_exports_home_created;
DROP TABLE app.data_exports;

DROP INDEX app.idx_member_invitations_expiry;
DROP INDEX app.idx_member_invitations_one_pending_member;
DROP TABLE app.member_invitations;

ALTER TABLE app.members DROP CONSTRAINT uq_members_home_id;

ALTER TABLE app.watches
    DROP CONSTRAINT ck_watches_schedule,
    DROP COLUMN notify_member_ids,
    DROP COLUMN every_minutes,
    DROP COLUMN at_times;

ALTER TABLE app.homes
    DROP CONSTRAINT ck_homes_checkin_channel,
    DROP CONSTRAINT ck_homes_checkin_days,
    DROP COLUMN storm_check_notify_member_ids,
    DROP COLUMN nightly_sweep_notify_member_ids,
    DROP COLUMN away_note,
    DROP COLUMN media_clips_enabled,
    DROP COLUMN media_photos_enabled,
    DROP COLUMN checkin_channel,
    DROP COLUMN checkin_days;

DROP FUNCTION IF EXISTS app.array_items_unique(anyarray);
