---
type: workflow
title: Change Requests and Approval
description: Traces change validation, pending confirmation records, verified approver checks, application and audit behavior, and a mismatch between ordinary caller-only approvals and the repository safety rule.
tags: [changes, confirmation, approval, safety]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-11T18:50:29.981Z
sources:
  - id: openwiki-source-8037e2358a2c4f9b2c722a11
    resource: repo://AGENTS.md
  - id: openwiki-source-a34feae52fb71dbfc7dbc1de
    resource: repo://packages/suresight_core/changes/confirmation_policy.py
  - id: openwiki-source-c48123b39ab1b68905dd263d
    resource: repo://packages/suresight_core/changes/confirmations.py
  - id: openwiki-source-2ae264ba4bdfce80b791af80
    resource: repo://services/api/confirmations.py
  - id: openwiki-source-55b55d389579e40a5e147029
    resource: repo://services/mcp/change_tool.py
  - id: openwiki-source-a4240bd49d4b534feab7f2f3
    resource: repo://tests/test_api_confirmations.py
  - id: openwiki-source-be8a5e1a76d569630d74c09b
    resource: repo://tests/test_change_application.py
generated: { by: "codex", at: "2026-12-11T18:50:29.981Z" }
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
the change log, and uses confirmation-scoped idempotency. Multi-party approval
waits for its required responses. Camera virtual-sensor settings require a
different accepted holder or manager. Media-sharing changes require the
requester and the single active person-at-home member.

For caller-only app confirmations, the API resumes the LangGraph conversation
after recording the response. The agent resumes with fresh signed claims and
the exact confirmation ID; it cannot supply a different batch or caller
identity. Declines, expiry, and superseding a pending request do not apply its
changes.

## Safety-rule mismatch in current code

The repository rule says a person never approves their own requested change
(`AGENTS.md`). Current ordinary change handling initializes the required
approver set to the requesting member and uses `caller_only`; the confirmation
policy explicitly requires that caller-only approver to be the caller. The API
then accepts that member's verified response. Therefore, the current
implementation permits a requester to approve their own ordinary request,
which conflicts with the stated rule. Camera virtual-sensor settings and media
sharing have separate independent-approver checks described above. This page
records the implementation and requirement mismatch; it does not characterize
ordinary caller-only approval as satisfying the safety rule.

Focused tests include `tests/test_change_application.py` and
`tests/test_api_confirmations.py`. They cover atomic/idempotent application,
pending requests not mutating targets, approver authorization, multi-party
transitions, and caller-only approval/resume behavior. See
[MCP Tools and Agent](../integrations/mcp-agent.md) for the tool boundary and
[Persistence and Authorization](../architecture/persistence.md) for identity
revalidation.
