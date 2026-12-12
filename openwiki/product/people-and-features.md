---
type: product-overview
title: People and Features
description: Explains the people SureSight is designed for, the user-facing workflows represented in the repository, and how to distinguish implemented behavior from product goals and active OpenSpec work.
tags: [product, users, features, safety]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-12T16:36:57.048Z
sources:
  - id: openwiki-source-b700cc2449edf563a35dcad9
    resource: repo://packages/suresight_core/alembic/versions/029_household_role_model.sql
  - id: openwiki-source-009f32fbf966287aa8dcadc4
    resource: repo://packages/suresight_core/changes/contracts.py
  - id: openwiki-source-2ad9236fc39ea242156f9d34
    resource: repo://packages/suresight_core/vision/bedrock_vision.py
  - id: openwiki-source-ffafcb952e10f05c97d13199
    resource: repo://services/mcp/home_read_views.py
  - id: openwiki-source-7f37c9ac763d468e6292b5f2
    resource: repo://services/worker/event_visual_checks.py
  - id: openwiki-source-c217dd4aca4c6b85156280b9
    resource: repo://services/worker/package_watch_jobs.py
  - id: openwiki-source-b54af5c0884a215ef306f091
    resource: repo://tests/test_mcp_home_read.py
  - id: openwiki-source-1da183e643c4daa13baa2ea3
    resource: repo://tests/test_package_watch_jobs.py
generated: { by: "codex", at: "2026-12-12T15:04:47.104Z" }
---

# People and Features

SureSight is designed to help an older adult living independently check in and
let their trusted circle receive useful, consent-based updates. The product
brief describes the intended experience; the API, core, worker, web app, tests,
and active OpenSpec changes show what is implemented or still being built.
See the [Web Companion](web-companion.md) page for browser workflows and the
[system map](../architecture/runtime.md) for service ownership.

## People SureSight serves

Each membership has one access level: `holder`, `manager`, or `circle_member`.
The separate `is_person_at_home` flag can add resident permissions to any of
those levels. A home has exactly one accepted holder matching its owner, at
most one accepted person-at-home member, and one membership per user. The
database and verified-session middleware enforce these facts; the model does
not infer a caller's roles from conversation text.

- **Holder:** Owns the home relationship and Ring subscription; receives the
  holder access-level permissions.
- **Manager:** Helps configure and operate the home, with access-level limits
  that exclude assigning managers, changing look-in access or pause, and
  deleting all data.
- **Circle member:** Receives configured alerts and has the circle-member
  access-level permissions.
- **Person at home:** An independent membership flag, not a fourth access
  level. The holder, manager, or circle member with this flag gains resident
  capabilities such as answering check-ins and resident-controlled settings.
- **System agent:** Performs scheduled or system-triggered work. It is not a
  human caller and cannot establish a person's identity or approve a change.

## User-facing features represented in the code

| Feature | User-facing behavior | Where to trace it |
| --- | --- | --- |
| Daily check-ins and escalation | A scheduled check-in can be answered through supported Alexa or web/SMS flows. When an expected response is missed, durable worker jobs escalate through configured circle members. | [`Check-ins and Escalation`](../workflows/check-ins.md), `services/api/routes/checkins.py`, `services/worker/checkin_jobs.py` |
| Notifications and emergency actions | The system routes configured alerts through the delivery integrations. Circle members can claim or close an emergency; those actions do not dispatch emergency services. | [`Delivery, Weather, and Billing`](../integrations/delivery-weather-billing.md), `services/mcp/emergency_tool.py`, `services/worker/emergency_jobs.py` |
| Camera questions and live view | An authorized person can request a bounded visual answer or start a consent-gated live camera session. Undelivered frames stay in memory; media is persisted only for delivery under the applicable policy. | [`Camera and Vision Workflows`](../workflows/camera-vision.md), `services/mcp/camera_check_tool.py`, `services/api/routes/live_camera.py` |
| Watches and camera health | Scheduled camera watches and health sweeps report actionable results. Battery camera watches have a daily look limit. | [`Camera and Vision Workflows`](../workflows/camera-vision.md), `services/worker/watch_jobs.py`, `services/worker/camera_sweep_jobs.py` |
| Package Waiting | A Ring `package_delivery` event opens Package Waiting directly. Eligible later Ring motion events can trigger a per-camera package crop check after subtype, cooldown, quality, crop-change, and battery-budget gates. | [`Camera and Vision Workflows`](../workflows/camera-vision.md), `services/worker/package_watch_jobs.py` |
| Event visual checks | A holder or manager can configure per-camera human and vehicle checks with separate approval. Checks require the feature to be enabled and current look-in consent, use an event-associated frame, and return a bounded visible-scene answer. | [`Camera and Vision Workflows`](../workflows/camera-vision.md), `services/worker/event_visual_checks.py` |
| Home activity | Authorized activity reads can show Ring reports, sensor transitions, and camera job records in time order; provider identifiers and media are omitted. | [`MCP Tools and Agent`](../integrations/mcp-agent.md), `services/mcp/home_read_views.py` |
| Alexa check-in and camera-state sensors | Alexa endpoints support check-in and non-identifying camera-state signals, including camera health, light, and Package Waiting states. Consent is checked before virtual sensor state is created or reported. | [`Alexa Integrations`](../integrations/alexa.md), `packages/suresight_core/alexa/smart_home.py`, `packages/suresight_core/alexa/smart_home_store.py` |
| Proposed changes with approval | A requested setting, schedule, or membership change is staged for review. The API verifies an authorized human approver before applying it. | [`Change Requests and Approval`](../workflows/change-approval.md), `services/mcp/change_tool.py` |
| Browser companion | Signed-in household members can view home information and use account, settings, confirmation, consent, notification, and live-camera screens. | [`Web Companion`](web-companion.md), `apps/web/src/app/` |
| Ring linking and subscription state | Ring OAuth and webhooks enter through the API; core Ring clients handle provider calls and subscription responses. External provider behavior remains subject to hardware/service verification. | [`Ring Integration`](../integrations/ring.md), `services/api/routes/ring_oauth.py`, `packages/suresight_core/billing/subscriptions.py` |
| Storm checks | Weather alerts can schedule a camera check, subject to the configured cooldown and available location data. | [`Delivery, Weather, and Billing`](../integrations/delivery-weather-billing.md), `services/worker/` |

External weather alert and location behavior should be treated according to
the current integration tests and relevant requirements; storm checks are not
an emergency-response service.

## Product goals and verification

Product goals can include behavior that is not implemented or externally
verified. Ring event context, configured visual checks, Package Waiting, and
the activity timeline are represented in the current code and tests. Ring
hardware frame timing and live provider behavior still require verification on
the relevant integration. Role descriptions here likewise must not substitute
for current authorization code.

For runtime ownership, see [`Runtime Architecture`](../architecture/runtime.md).
For exact requirements and acceptance status, consult the applicable OpenSpec
scenarios in a source checkout rather than copying a task list into this page.

## Safety boundaries

- Caller identity comes from a verified session, not model-supplied arguments.
- Membership, access level, and the person-at-home flag are read from the
  verified session and current database state. Actions requiring an independent
  approval check use a different accepted approver; resident consent and
  resident-controlled settings are attributed to the resident, even when that
  person is also the holder.
- Camera look-ins and check-ins are consent-gated. Undelivered camera frames
  are not retained as a product history.
- SureSight does not perform biometrics, person identification, intruder
  identification, routine tracking, automated emergency dispatch, or spoken
  security announcements.
- SureSight provides factual notifications and is not an emergency-response
  service.
