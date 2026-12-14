---
type: workflow
title: Durable Jobs and Scheduling
description: Explains PostgreSQL-backed worker jobs, lease-fenced claiming, retries and dead letters, periodic schedule reconciliation, and worker-loop supervision.
tags: [jobs, worker, scheduling, reliability]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-14T03:12:23.505Z
sources:
  - id: openwiki-source-3e1854aeff5322618d913af7
    resource: repo://packages/suresight_core/alexa/smart_home_store.py
  - id: openwiki-source-40910e76d8deb4a540dd6cd5
    resource: repo://packages/suresight_core/jobs/worker_jobs.py
  - id: openwiki-source-9380354b377a170b55bb380e
    resource: repo://packages/suresight_core/ring/home_activity.py
  - id: openwiki-source-edeb77f70aa2a875a4000659
    resource: repo://packages/suresight_core/ring/webhook_followups.py
  - id: openwiki-source-25555d481434b1d6fb8ec70f
    resource: repo://services/worker/reconciler.py
  - id: openwiki-source-74f0a60e8ba9c1a0c231a1d0
    resource: repo://services/worker/status.py
  - id: openwiki-source-086624e3a2fa24d546aadf89
    resource: repo://services/worker/supervision.py
  - id: openwiki-source-99c9945eadc9136cfbdc1a5d
    resource: repo://tests/test_worker_ring_webhook_followups.py
  - id: openwiki-source-ad7ba2299bc89307ab93c17c
    resource: repo://tests/test_worker_supervision.py
generated: { by: "codex", at: "2026-12-14T02:36:22.277Z" }
---

# Durable Jobs and Scheduling

Background work is stored in `app.worker_jobs` and consumed by the Python
worker. Producers enqueue jobs transactionally with the state changes that
require follow-up, using request IDs, optional idempotency keys, parent/child
references, and trace context. Job payloads are persisted; operations and
metrics should inspect bounded metadata rather than sensitive payloads.

## Claim, lease, and completion

Workers claim due rows in a transaction using `FOR UPDATE SKIP LOCKED`, which
allows multiple replicas to compete without claiming the same row at once.
Claiming sets the worker ID, increments attempts, and creates a 180-second
lease. Heartbeats extend only the current owner's unexpired lease. Completion
and failure updates are fenced by job ID, worker ID, running status, and the
unexpired lease, so a worker that lost ownership cannot overwrite a newer
attempt.

Failures are retried with exponential backoff and jitter, capped at one hour.
After the configured attempt limit, a job becomes dead; expired final leases
also move to dead. Successful jobs are retained for 30 days and dead jobs for
90 days before pruning. A terminal Ring-link notification failure is logged as
a critical job error.

## Dispatch and reconciliation

The runner dispatches known job kinds to deterministic handlers, persists
results, and records safe error codes. A periodic reconciler materializes
camera schedules, enqueues sweep deadlines, reconciles stuck camera children
and deliveries, prunes old jobs, and updates queue metrics.

Worker loops report heartbeats and success to `LoopHealth`. Transient failures
use capped exponential delays and repeated failures mark the loop degraded.
Readiness fails when a supervised loop stops, becomes unhealthy, misses its
heartbeat, or the application schema is behind its configured migration head.
Fatal loop errors ask the process to shut down while supervision handles
remaining loops.

Ring webhook follow-ups project each accepted event idempotently into the home
activity table, preserving the provider's event type, exact subtype, opaque
identifiers, and timestamp metadata. Motion follow-up jobs carry the original
event type and subtype into camera feature routing; missing and unfamiliar
subtypes are preserved instead of being replaced with a guessed category.
Ring `button_press` events are recorded as distinct doorbell activity and
acknowledged without creating a motion camera follow-up. Package-delivery motion
opens Package Waiting without capture or model analysis. Each motion-ended event
can reserve a follow-up pair: one look immediately and one about 30 seconds
later, with at most three pairs per incident. Every look outcome is recorded on
its durable worker job. Eligible motion checks apply the per-camera cooldown;
the battery look limit applies when battery support is enabled, which remains
off by default.
Alexa virtual-sensor transitions also use request-scoped idempotency when a
single state update is retried.

## Verification and operations

`tests/test_worker_runner.py` and `tests/test_worker_job_records.py` cover job
claiming, dispatch, records, and trace context. `tests/test_worker_supervision.py`
checks backoff, readiness, and fatal-loop handling. Dead-letter inspection and
retry operations must use supported worker operations rather than direct row
edits.

Related workflows: [Camera and Vision Workflows](camera-vision.md). See
[Persistence and Authorization](../architecture/persistence.md)
for database roles and [Testing and Operations](../operations/testing.md) for
migration and CI gates.
