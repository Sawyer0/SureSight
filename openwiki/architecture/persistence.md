---
type: architecture
title: Persistence and Authorization
description: Explains how SureSight separates application state from agent checkpoints, scopes database credentials by service, and revalidates signed MCP identities against current membership.
tags: [persistence, authorization, postgres, security]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-12T16:36:57.048Z
sources:
  - id: openwiki-source-b79fbbd921df689b4bbdc82f
    resource: repo://docker-compose.yml
  - id: openwiki-source-b69434e7b081e23103bf6f81
    resource: repo://packages/suresight_core/alembic/env.py
  - id: openwiki-source-77daa5f20abde070488606a0
    resource: repo://packages/suresight_core/alembic/versions/031_ring_home_activity_event.sql
  - id: openwiki-source-1b062425b27756c193ff20ca
    resource: repo://packages/suresight_core/alembic/versions/032_alexa_sensor_transitions.sql
  - id: openwiki-source-a07f7974194ea36020434eeb
    resource: repo://packages/suresight_core/alembic/versions/033_package_crop_references.sql
  - id: openwiki-source-75ff33b75a97c72ff1bd183b
    resource: repo://packages/suresight_core/alembic/versions/034_camera_observation_health.sql
  - id: openwiki-source-f924e0d8c2feb3771a15324b
    resource: repo://packages/suresight_core/alexa/camera_health.py
  - id: openwiki-source-3e1854aeff5322618d913af7
    resource: repo://packages/suresight_core/alexa/smart_home_store.py
  - id: openwiki-source-8e9a402dd516bbf600a37081
    resource: repo://packages/suresight_core/authz/membership.py
  - id: openwiki-source-ab45a10d6472c0bde8ab8fc0
    resource: repo://packages/suresight_core/authz/session_tokens.py
  - id: openwiki-source-ee4790e7cfb333eace9d7789
    resource: repo://packages/suresight_core/db/pools.py
  - id: openwiki-source-bb4f649a0f751aa1c742b42a
    resource: repo://packages/suresight_core/db/readiness.py
  - id: openwiki-source-9380354b377a170b55bb380e
    resource: repo://packages/suresight_core/ring/home_activity.py
  - id: openwiki-source-edeb77f70aa2a875a4000659
    resource: repo://packages/suresight_core/ring/webhook_followups.py
  - id: openwiki-source-3e527b7da39d998004367347
    resource: repo://services/mcp/authentication.py
  - id: openwiki-source-3d3fead0d53cbae5c1d3f2c1
    resource: repo://services/worker/camera_executor.py
  - id: openwiki-source-c217dd4aca4c6b85156280b9
    resource: repo://services/worker/package_watch_jobs.py
  - id: openwiki-source-544d782703181952f7c89646
    resource: repo://services/worker/watch_state.py
  - id: openwiki-source-d0a06f7767bc01ec82746b7c
    resource: repo://services/worker/worker_metrics.py
  - id: openwiki-source-c7daeffe317777757e921c55
    resource: repo://tests/test_import_boundaries.py
generated: { by: "codex", at: "2026-12-12T16:36:57.048Z" }
---

# Persistence and Authorization

SureSight uses PostgreSQL for application state and durable work. Application
tables live in the `app` schema; LangGraph conversation checkpoints use the
separate `langgraph` schema. Alembic revisions in
`packages/suresight_core/alembic/versions/` define the application schema, with
the migration environment targeting the direct database endpoint and storing
its revision marker in `app.alembic_version`.

## Home activity and camera state

Ring webhook records are projected once into `app.home_activity_events`, which
stores the linked home and camera, event type and exact subtype, opaque provider
identifiers, provider timestamp, and receipt time. Alexa virtual-sensor state
changes are appended to `app.alexa_virtual_sensor_transitions`; repeated writes
for the same request do not create another transition. The activity view reads
these records without exposing provider identifiers or media.

Unknown motion subtype counts can be queried by their exact label from the
durable activity rows. The worker also emits the exact unknown label in
structured logs while its metric remains one bounded aggregate counter.

Package Waiting keeps compact crop signatures on the camera device row so a new
Ring event can be compared with the previous package-area view without retaining
a frame. A new eligible event is required after the 60-second per-camera
cooldown; cooldown expiry does not schedule work. Battery cameras share a
12-capture home-local-day limit, and Nova Lite runs only after quality checks
and a qualifying crop change within the configured package drop zone. Camera
quality outcomes are stored in an idempotency ledger keyed by observation
source; repeated processing of the same frame or event cannot add another
failure strike. Per-camera event-check configuration is stored with camera
settings, while frame bytes remain in memory unless delivered to a user.

## Database roles and connections

Connection pools are built from explicit role-specific DSNs. Runtime pools use
autocommit and disable prepared statements for pooler compatibility. Separate
helpers distinguish the direct migration connection from read-only and
read-write runtime connections; missing DSNs and invalid pool bounds fail
immediately. The worker opens bounded connections with a connect timeout and
statement timeout.

The bootstrap SQL establishes separate application migration, read-write,
read-only, account-purge, and LangGraph roles. MCP maps each tool to the
least-privilege application pool it needs. The role integration tests exercise
schema isolation, writes denied to read-only roles, and future-object grants.

## Identity and authorization

The private MCP boundary accepts short-lived HMAC-signed session tokens. The
claims bind issuer, audience, user/member/home identifiers, role, look-in
permission, channel, and optional thread or confirmation context. Verification
checks the signature, strict claim shape, issuer and audience, ULID identifiers,
and a lifetime capped at 120 seconds.

Household membership stores one access level (`holder`, `manager`, or
`circle_member`) plus an independent `is_person_at_home` flag. The database
enforces one membership per user and home, exactly one accepted holder matching
the home owner, and at most one accepted person-at-home membership. This lets a
holder or circle member also receive person-at-home permissions without
combining multiple access-level roles. Approval and change-audit records retain
both the access level and person-at-home context of the actor.

For member sessions, authorization rechecks the current membership in
PostgreSQL: it must still be accepted, the user and home must match, and the
access level, person-at-home flag, and camera look-in permission must equal the
signed claims. A `system_agent` session is the explicit non-member case. Caller
identity comes from the verified token, never from tool arguments. This means
revoking or changing membership invalidates an otherwise unexpired session at
the MCP boundary.

Browser live-camera sessions use a separate signed ticket bound to the user,
member, home, camera, role, and optional delivered snapshot URL. Tickets expire
within three minutes; the caller persists their nonce for one-use enforcement.
They are distinct from the MCP session token and only authorize the specific
live-view resource represented by their claims.

## Readiness and boundaries

Application service readiness checks both database connectivity and the
configured Alembic head. Agent readiness checks the LangGraph checkpoint
tables. The import-boundary test enforces one-way dependencies: services can
use the shared core, while core code cannot import services or the web app.

Representative checks are `tests/test_database_roles.py`, `tests/test_authz.py`,
and `tests/test_import_boundaries.py`. For change approval state transitions,
see [Verified Change Approval](../workflows/change-approval.md); for worker job
state and lease handling, see [Durable Jobs and Scheduling](../workflows/durable-jobs.md).
