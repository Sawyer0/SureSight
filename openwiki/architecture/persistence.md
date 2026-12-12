---
type: architecture
title: Persistence and Authorization
description: Explains how SureSight separates application state from agent checkpoints, scopes database credentials by service, and revalidates signed MCP identities against current membership.
tags: [persistence, authorization, postgres, security]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-11T18:50:29.981Z
sources:
  - id: openwiki-source-b79fbbd921df689b4bbdc82f
    resource: repo://docker-compose.yml
  - id: openwiki-source-b69434e7b081e23103bf6f81
    resource: repo://packages/suresight_core/alembic/env.py
  - id: openwiki-source-8e9a402dd516bbf600a37081
    resource: repo://packages/suresight_core/authz/membership.py
  - id: openwiki-source-ab45a10d6472c0bde8ab8fc0
    resource: repo://packages/suresight_core/authz/session_tokens.py
  - id: openwiki-source-ee4790e7cfb333eace9d7789
    resource: repo://packages/suresight_core/db/pools.py
  - id: openwiki-source-bb4f649a0f751aa1c742b42a
    resource: repo://packages/suresight_core/db/readiness.py
  - id: openwiki-source-3e527b7da39d998004367347
    resource: repo://services/mcp/authentication.py
  - id: openwiki-source-c7daeffe317777757e921c55
    resource: repo://tests/test_import_boundaries.py
generated: { by: "codex", at: "2026-12-11T18:50:29.981Z" }
---

# Persistence and Authorization

SureSight uses PostgreSQL for application state and durable work. Application
tables live in the `app` schema; LangGraph conversation checkpoints use the
separate `langgraph` schema. Alembic revisions in
`packages/suresight_core/alembic/versions/` define the application schema, with
the migration environment targeting the direct database endpoint and storing
its revision marker in `app.alembic_version`.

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

For member sessions, authorization then rechecks the member row in PostgreSQL:
the membership must still be accepted, the user and home must match, and the
current role and camera look-in permission must equal the signed claims. A
`system_agent` session is the explicit non-member case. Caller identity comes
from the verified token, never from tool arguments. This means revoking or
changing membership invalidates an otherwise unexpired session at the MCP
boundary.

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
