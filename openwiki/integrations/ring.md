---
type: integration
title: Ring Integration
description: Documents the Ring OAuth token lifecycle, encrypted token storage, raw-body webhook intake, and durable worker follow-up boundary.
tags: [ring, oauth, webhooks, tokens]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-11T18:50:29.981Z
sources:
  - id: openwiki-source-35a1239809a24546c121264b
    resource: repo://packages/suresight_core/ring/crypto.py
  - id: openwiki-source-e526fdcccaaee84a85b2cf34
    resource: repo://packages/suresight_core/ring/tokens.py
  - id: openwiki-source-d8e152e68dd4046a4782ac3e
    resource: repo://packages/suresight_core/ring/webhooks.py
  - id: openwiki-source-074839fc60670a42c1541e7d
    resource: repo://services/api/routes/ring_webhooks.py
  - id: openwiki-source-27db10e8b34c3625f46ffa6d
    resource: repo://services/worker/ring_webhook_followups.py
generated: { by: "codex", at: "2026-12-11T18:50:29.981Z" }
---

# Ring Integration

Ring integration code is split between API ingress, the reusable core under
`packages/suresight_core/ring/`, and worker follow-up processing. The API
handles OAuth callbacks and signed webhooks; the core validates provider data,
owns token and link state, and enqueues durable work; workers process deferred
follow-ups and call Ring through the core client.

## OAuth and token lifecycle

Linking associates a Ring account and location with a SureSight home. Access
and refresh tokens are encrypted at rest with versioned AES-256-GCM keyrings.
Associated data binds each ciphertext to its Ring link, token kind, and key
version. Keys and Ring credentials are loaded through settings.

`get_ring_token` locks the link row while checking expiry and refreshing, so
concurrent callers serialize token rotation. An access token within five
minutes of expiry is refreshed; new access and refresh tokens are encrypted
and stored together. A provider `invalid_grant` marks the link broken and
enqueues a relinking notification. Other refresh errors remain errors instead
of silently substituting stale credentials.

## Webhook intake and follow-up

The API route at `/webhooks/ring` verifies an HMAC-SHA256 signature over the
exact raw request body before parsing or persisting it. The core inserts a
deduplicated event in `app.ring_webhook_events` and enqueues its
`ring_webhook_followup` job in the same database transaction. Duplicate
delivery returns an accepted duplicate result without creating another job.

The worker polls durable follow-up jobs and delegates processing to the Ring
core. This keeps provider side effects outside the HTTP acknowledgement path
and allows retry and lease behavior to be handled by the durable job system.

## Verification limits

`tests/test_ring_oauth.py`, `tests/test_ring_tokens.py`,
`tests/test_ring_webhooks.py`, and `tests/test_worker_ring_webhook_followups.py`
exercise the local request, cryptography, persistence, and job contracts.
Repository tests do not establish live-device transport timing, battery
reporting, provider media error behavior, or egress allowlisting. Those
external behaviors remain unverified until checked against the relevant Ring
hardware or service.

Related pages: [Persistence and Authorization](../architecture/persistence.md),
[Camera and Vision Workflows](../workflows/camera-vision.md), and
[Delivery, Weather, and Billing](delivery-weather-billing.md).
