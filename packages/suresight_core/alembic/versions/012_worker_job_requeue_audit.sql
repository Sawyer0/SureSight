CREATE TABLE app.worker_job_requeue_audit (
    id BIGSERIAL PRIMARY KEY,
    job_id BIGINT NOT NULL CHECK (job_id > 0),
    operator_id TEXT NOT NULL CHECK (length(operator_id) BETWEEN 1 AND 80),
    previous_status TEXT NOT NULL CHECK (previous_status = 'dead'),
    requeued_at TIMESTAMPTZ NOT NULL
);

CREATE INDEX idx_worker_job_requeue_audit_operator_time
    ON app.worker_job_requeue_audit (operator_id, requeued_at DESC);
