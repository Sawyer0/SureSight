ALTER TABLE app.worker_jobs DROP CONSTRAINT ck_worker_jobs_kind;
ALTER TABLE app.worker_jobs ADD CONSTRAINT ck_worker_jobs_kind
    CHECK (kind IN (
        'check_in_due', 'check_in_missed', 'emergency_wave', 'confirmation_resume',
        'camera_look', 'nightly_sweep', 'sweep_aggregate', 'storm_check', 'watch',
        'ring_webhook_followup', 'ring_link_lapsed', 'change_applied',
        'member_invitation', 'data_export', 'ring_account_unlink', 'change_expired',
        'change_confirmation', 'ring_integration_completion', 'slo_evaluation'
    ));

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
