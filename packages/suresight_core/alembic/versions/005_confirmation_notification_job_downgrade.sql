DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM app.worker_jobs WHERE kind = 'change_confirmation') THEN
        RAISE EXCEPTION 'Cannot remove change_confirmation while jobs still exist';
    END IF;
END;
$$;
ALTER TABLE app.worker_jobs DROP CONSTRAINT ck_worker_jobs_kind;
ALTER TABLE app.worker_jobs ADD CONSTRAINT ck_worker_jobs_kind
    CHECK (kind IN (
        'check_in_due', 'check_in_missed', 'emergency_wave', 'confirmation_resume',
        'camera_look', 'nightly_sweep', 'sweep_aggregate', 'storm_check', 'watch',
        'ring_webhook_followup', 'ring_link_lapsed', 'change_applied',
        'member_invitation', 'data_export', 'ring_account_unlink', 'change_expired'
    ));
