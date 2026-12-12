---
type: product-overview
title: People and Features
description: Explains the people SureSight is designed for, the user-facing workflows represented in the repository, and how to distinguish implemented behavior from product goals and active OpenSpec work.
tags: [product, users, features, safety]
---

# People and Features

SureSight is designed to help an older adult living independently check in and
let their trusted circle receive useful, consent-based updates. The product
brief describes the intended experience; the API, core, worker, web app, tests,
and active OpenSpec changes show what is implemented or still being built.
See the [Web Companion](web-companion.md) page for browser workflows and the
[system map](../architecture/runtime.md) for service ownership.

## People SureSight serves

These roles describe how people participate; they are not a complete
authorization matrix. Authorization is enforced from verified session
identity and persisted home membership, and role-permission alignment is
being refined in active work.

- **Holder:** Connects the Ring location and owns its subscription.
- **Manager:** Helps configure the home and respond to alerts. The product brief
  excludes billing management, account deletion, and assigning another manager
  from this role.
- **Person at home:** Receives and answers check-ins. Check-ins and camera
  look-ins require the relevant consent.
- **Circle member:** Receives configured alerts and can claim or close an
  emergency.
- **System agent:** Performs scheduled or system-triggered work. It is not a
  human caller and cannot establish a person's identity or approve a change.

## User-facing features represented in the code

| Feature | User-facing behavior | Where to trace it |
| --- | --- | --- |
| Daily check-ins and escalation | A scheduled check-in can be answered through supported Alexa or web/SMS flows. When an expected response is missed, durable worker jobs escalate through configured circle members. | [`Check-ins and Escalation`](../workflows/check-ins.md), `services/api/routes/checkins.py`, `services/worker/checkin_jobs.py` |
| Notifications and emergency actions | The system routes configured alerts through the delivery integrations. Circle members can claim or close an emergency; those actions do not dispatch emergency services. | [`Delivery, Weather, and Billing`](../integrations/delivery-weather-billing.md), `services/mcp/emergency_tool.py`, `services/worker/emergency_jobs.py` |
| Camera questions and live view | An authorized person can request a bounded visual answer or start a consent-gated live camera session. Undelivered frames stay in memory; media is persisted only for delivery under the applicable policy. | [`Camera and Vision Workflows`](../workflows/camera-vision.md), `services/mcp/camera_check_tool.py`, `services/api/routes/live_camera.py` |
| Watches and camera health | Scheduled camera watches and health sweeps report actionable results. Battery camera watches have a daily look limit. | [`Camera and Vision Workflows`](../workflows/camera-vision.md), `services/worker/watch_jobs.py`, `services/worker/camera_sweep_jobs.py` |
| Alexa check-in and camera-state sensors | Alexa endpoints support check-in and non-identifying camera-state signals, including camera health, light, and Package Waiting states. Consent is checked before virtual sensor state is created or reported. | [`Alexa Integrations`](../integrations/alexa.md), `packages/suresight_core/alexa/smart_home.py`, `packages/suresight_core/alexa/smart_home_store.py` |
| Proposed changes with approval | A requested setting, schedule, or membership change is staged for review. The API verifies an authorized human approver before applying it. | [`Change Requests and Approval`](../workflows/change-approval.md), `services/mcp/change_tool.py` |
| Browser companion | Signed-in household members can view home information and use account, settings, confirmation, consent, notification, and live-camera screens. | [`Web Companion`](web-companion.md), `apps/web/src/app/` |
| Ring linking and subscription state | Ring OAuth and webhooks enter through the API; core Ring clients handle provider calls and subscription responses. External provider behavior remains subject to hardware/service verification. | [`Ring Integration`](../integrations/ring.md), `services/api/routes/ring_oauth.py`, `packages/suresight_core/billing/subscriptions.py` |
| Storm checks | Weather alerts can schedule a camera check, subject to the configured cooldown and available location data. | [`Delivery, Weather, and Billing`](../integrations/delivery-weather-billing.md), `services/worker/` |

External weather alert and location behavior should be treated according to
the current integration tests and relevant requirements; storm checks are not
an emergency-response service.

## Product goals and work in progress

Product goals can include behavior that is not implemented or externally
verified. Additional Ring event context, visual response behavior, and an
activity timeline are in active development; those proposals should not be
described as shipped until the implementation and acceptance scenarios are
complete. Role descriptions here likewise must not substitute for current
authorization code.

For runtime ownership, see [`Runtime Architecture`](../architecture/runtime.md).
For exact requirements and acceptance status, consult the applicable OpenSpec
scenarios in a source checkout rather than copying a task list into this page.

## Safety boundaries

- Caller identity comes from a verified session, not model-supplied arguments.
- A person cannot approve their own requested change; a verified human channel
  is required for approval.
- Camera look-ins and check-ins are consent-gated. Undelivered camera frames
  are not retained as a product history.
- SureSight does not perform biometrics, person identification, intruder
  identification, routine tracking, automated emergency dispatch, or spoken
  security announcements.
- SureSight provides factual notifications and is not an emergency-response
  service.
