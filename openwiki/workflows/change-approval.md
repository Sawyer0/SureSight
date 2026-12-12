---
type: workflow
title: Change Requests and Approval
description: Traces change validation, pending confirmation records, verified approver checks, application and audit behavior, and role-specific independent approval rules.
tags: [changes, confirmation, approval, safety]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-12T15:04:47.104Z
sources:
  - id: openwiki-source-8037e2358a2c4f9b2c722a11
    resource: repo://AGENTS.md
  - id: openwiki-source-a34feae52fb71dbfc7dbc1de
    resource: repo://packages/suresight_core/changes/confirmation_policy.py
  - id: openwiki-source-c48123b39ab1b68905dd263d
    resource: repo://packages/suresight_core/changes/confirmations.py
  - id: openwiki-source-55b55d389579e40a5e147029
    resource: repo://services/mcp/change_tool.py
  - id: openwiki-source-a4240bd49d4b534feab7f2f3
    resource: repo://tests/test_api_confirmations.py
  - id: openwiki-source-cea0e9655cccd908dded3d05
    resource: repo://tests/test_camera_settings_confirmation_policy.py
  - id: openwiki-source-be8a5e1a76d569630d74c09b
    resource: repo://tests/test_change_application.py
generated: { by: "codex", at: "2026-12-12T15:04:47.104Z" }
---

# Change Requests and Approval

Change requests enter through the MCP `change` tool. The tool verifies the
home scope from the signed MCP session, validates the requested batch against
the caller's role, canonicalizes it for deduplication, and persists a pending
confirmation. No target setting is changed while the request remains pending.

## Confirmation lifecycle

Pending records store the actor, validated changes, approval mode, required
approver member IDs, batch hash, optional LangGraph thread, and expiry. The
creation path rechecks the actor and required members against current accepted
home membership. Duplicate pending batches reuse the persisted confirmation.
Pending confirmations expire after 15 minutes; expiry and conversation resume
work is handled through durable jobs.

The API confirmation route identifies the approver from the verified web
session and checks that this active member is in the stored required-approver
set. A completed approval is applied through the transactional core change
application path; it revalidates the approved batch and actor state, records
the change log, and uses confirmation-scoped idempotency. Access-granting
changes (including invitations, manager or resident assignment, look-in
access, camera virtual-sensor settings, and camera event-check settings)
require a different accepted holder or manager. Media-sharing changes require approval by a different
accepted person-at-home member. If the requester holds the role or resident
flag too, the independent approver still must be a different member and
user. The audit context records both the actor's access level and
person-at-home flag.

For caller-only app confirmations, the API resumes the LangGraph conversation
after recording the response. The agent resumes with fresh signed claims and
the exact confirmation ID; it cannot supply a different batch or caller
identity. Declines, expiry, and superseding a pending request do not apply its
changes.

## Approval checks in practice

Ordinary caller-controlled settings use the requester's verified response as
their consent. Self-approval is blocked where the action grants access or
changes another person's permissions: those requests require a different
accepted holder or manager. Media sharing requires a different accepted
person-at-home member. A person may hold an access level and the person-at-home
flag together; audit rows record both contexts. The implementation follows
these action-specific approval checks, while `AGENTS.md` still contains a
broader sentence prohibiting all requester self-approval. That repository
policy wording remains inconsistent with caller-only resident consent and needs
to be aligned separately.

Focused tests include `tests/test_change_application.py` and
`tests/test_api_confirmations.py`. They cover atomic/idempotent application,
pending requests not mutating targets, approver authorization, multi-party
transitions, and caller-only approval/resume behavior. See
[MCP Tools and Agent](../integrations/mcp-agent.md) for the tool boundary and
[Persistence and Authorization](../architecture/persistence.md) for identity
revalidation.
