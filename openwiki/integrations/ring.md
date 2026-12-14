---
type: integration
title: Ring Integration
description: Documents the Ring OAuth token lifecycle, encrypted token storage, raw-body webhook intake, and durable worker follow-up boundary.
tags: [ring, oauth, webhooks, tokens]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-14T00:34:45.898Z
sources:
  - id: openwiki-source-35a1239809a24546c121264b
    resource: repo://packages/suresight_core/ring/crypto.py
  - id: openwiki-source-093f1489408f6515cf2707cc
    resource: repo://packages/suresight_core/ring/device_discovery.py
  - id: openwiki-source-9380354b377a170b55bb380e
    resource: repo://packages/suresight_core/ring/home_activity.py
  - id: openwiki-source-e526fdcccaaee84a85b2cf34
    resource: repo://packages/suresight_core/ring/tokens.py
  - id: openwiki-source-edeb77f70aa2a875a4000659
    resource: repo://packages/suresight_core/ring/webhook_followups.py
  - id: openwiki-source-d8e152e68dd4046a4782ac3e
    resource: repo://packages/suresight_core/ring/webhooks.py
  - id: openwiki-source-f25dc824fdfa5a7204f283cb
    resource: repo://services/api/routes/live_camera_start.py
  - id: openwiki-source-9c4815c0cbf62527c73b49d5
    resource: repo://services/api/routes/ring_oauth.py
  - id: openwiki-source-074839fc60670a42c1541e7d
    resource: repo://services/api/routes/ring_webhooks.py
  - id: openwiki-source-27db10e8b34c3625f46ffa6d
    resource: repo://services/worker/ring_webhook_followups.py
  - id: openwiki-source-d0a06f7767bc01ec82746b7c
    resource: repo://services/worker/worker_metrics.py
  - id: openwiki-source-99c9945eadc9136cfbdc1a5d
    resource: repo://tests/test_worker_ring_webhook_followups.py
generated: { by: "codex", at: "2026-12-14T00:34:45.898Z" }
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

During follow-up, Ring events are also projected into
`app.home_activity_events` as bounded timeline metadata. The projection keeps
Ring's event type, exact optional `attributes.sub_type`, provider event and
request IDs, device ID, and provider timestamp; it does not collapse motion
subtypes into a SureSight label. Motion follow-up carries the original event
type and subtype into queued watch and package-watch jobs. Recognized subtype
values can drive explicit product rules, while unknown values are retained and
logged with their exact label for later review. A bounded aggregate counter
tracks their volume without adding subtype labels to metric dimensions. Exact
unknown-label counts can also be queried from the durable activity records.

The worker dispatches device status, integration removal, subscriptions, motion,
and `button_press` explicitly. A button press is retained as a distinct linked
doorbell event and acknowledged as recorded; it does not create motion work or
infer another state change. The event appears in the bounded activity history.
This repository currently has no separately configured doorbell notification
workflow to trigger. Other unrecognized event types are retained for diagnosis
and cause no inferred product action.

## Camera selection and live viewing

After OAuth, camera discovery requests `/v1/devices?include=capabilities,status`.
The replaceable camera classifier requires a video capability with populated
`max_resolution` and `codecs`; ambiguous devices are logged and excluded.
Selection is limited to cameras covered by the union of active device-scoped and
location-scoped subscription entitlements. Camera records retain their
`is_camera` classification, which is refreshed when Ring inventory changes.

The web dashboard presents each camera's latest delivered snapshot and status.
A Live action opens one camera in the browser through Ring's WHEP session path;
there is no multi-camera live grid. The session is capped at 30 seconds for
battery cameras and 60 seconds for wired cameras. A Ring 503 is treated as
offline. The UI tells users that live views appear in Ring history. Ring stamps
its own logo, device ID, app name, and time on returned media; SureSight masks
those corners during camera checks.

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
