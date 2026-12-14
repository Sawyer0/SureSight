---
type: product-overview
title: People and Features
description: Explains the people SureSight is designed for, the user-facing workflows represented in the repository, and how to distinguish implemented behavior from product goals and active OpenSpec work.
tags: [product, users, features, safety]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-14T00:34:45.898Z
sources:
  - id: openwiki-source-b700cc2449edf563a35dcad9
    resource: repo://packages/suresight_core/alembic/versions/029_household_role_model.sql
  - id: openwiki-source-8b7f35bebaefde4ab3987124
    resource: repo://packages/suresight_core/alembic/versions/039_package_followup_caps.sql
  - id: openwiki-source-009f32fbf966287aa8dcadc4
    resource: repo://packages/suresight_core/changes/contracts.py
  - id: openwiki-source-ffafcb952e10f05c97d13199
    resource: repo://services/mcp/home_read_views.py
  - id: openwiki-source-7f37c9ac763d468e6292b5f2
    resource: repo://services/worker/event_visual_checks.py
  - id: openwiki-source-c217dd4aca4c6b85156280b9
    resource: repo://services/worker/package_watch_jobs.py
  - id: openwiki-source-b54af5c0884a215ef306f091
    resource: repo://tests/test_mcp_home_read.py
generated: { by: "codex", at: "2026-12-14T00:34:45.898Z" }
---

# People and Features

SureSight's V1 product centers on a verified account holder and their Ring
cameras. The API, core, worker, web app, tests, and active OpenSpec changes
show what is implemented or still being built. See the [Web Companion](web-companion.md)
page for browser workflows and the [system map](../architecture/runtime.md) for
service ownership.

## People SureSight serves

V1 has one human account role: the verified `holder`. The `system_agent` is a
non-member identity for system-triggered work. MCP member sessions require the
accepted holder, and the API derives caller identity from the verified session.

- **Holder:** Owns the account and can manage their own connected cameras,
  settings, and data.
- **System agent:** Performs scheduled or system-triggered work. It is not a
  human caller and cannot establish a person's identity or approve a change.

## User-facing features represented in the code

| Feature | User-facing behavior | Where to trace it |
| --- | --- | --- |
| Camera health | The dashboard reports camera status, latest snapshot, confirmed needs-light state, and supported live view. | [`Web Companion`](web-companion.md), [`Camera and Vision Workflows`](../workflows/camera-vision.md) |
| Camera questions and live view | The holder can request a bounded visual answer or start one camera's time-limited browser live view. Undelivered frames stay in memory; delivered media is persisted under the applicable policy. | [`Camera and Vision Workflows`](../workflows/camera-vision.md), `services/mcp/camera_check_tool.py`, `services/api/routes/live_camera_start.py` |
| Watches and camera health | Scheduled camera watches and health sweeps report actionable results. Battery camera watches have a daily look limit. | [`Camera and Vision Workflows`](../workflows/camera-vision.md), `services/worker/watch_jobs.py`, `services/worker/camera_sweep_jobs.py` |
| Package Waiting | A Ring `package_delivery` event opens Package Waiting directly. Eligible later Ring motion events can trigger a per-camera package crop check after subtype, cooldown, quality, crop-change, and battery-budget gates. | [`Camera and Vision Workflows`](../workflows/camera-vision.md), `services/worker/package_watch_jobs.py` |
| Event visual checks | Optional event checks remain behind flags and require current look-in consent. | [`Camera and Vision Workflows`](../workflows/camera-vision.md), `services/worker/event_visual_checks.py` |
| Home activity | Authorized activity reads can show Ring reports, sensor transitions, and camera job records in time order; provider identifiers and media are omitted. | [`MCP Tools and Agent`](../integrations/mcp-agent.md), `services/mcp/home_read_views.py` |
| Alexa current-state answers | The Alexa skill answers whether cameras are watching, which camera needs attention, and whether a package is waiting. | [`Alexa Integrations`](../integrations/alexa.md), `services/api/alexa_persistence.py` |
| Account deletion | The verified holder can request deletion after reviewing the scope and typing `DELETE MY DATA`; the service sends a confirmation email. | `services/api/routes/account.py` |
| Browser companion | Signed-in household members can view home information and use account, settings, confirmation, consent, notification, and live-camera screens. | [`Web Companion`](web-companion.md), `apps/web/src/app/` |
| Ring linking and subscription state | Ring OAuth and webhooks enter through the API; core Ring clients handle provider calls and subscription responses. External provider behavior remains subject to hardware/service verification. | [`Ring Integration`](../integrations/ring.md), `services/api/routes/ring_oauth.py`, `packages/suresight_core/billing/subscriptions.py` |
| Package wait setting | The holder can set how long Package Waiting remains open; the default is three hours and the supported range is one to 24 hours. | `services/api/routes/condition_alert_settings.py`, `packages/suresight_core/alembic/versions/041_condition_alert_outbox.sql` |

Ring transport and Echo routine behavior require verification on the relevant
hardware; repository tests establish software behavior only.

## Product goals and verification

Feature flags keep hardware-dependent checks off by default until verified.
Battery-specific behavior is not enabled without a supported battery camera.

For runtime ownership, see [`Runtime Architecture`](../architecture/runtime.md).
For exact requirements and acceptance status, consult the applicable OpenSpec
scenarios in a source checkout rather than copying a task list into this page.

## Safety boundaries

- Caller identity comes from a verified session, not model-supplied arguments.
- Camera look-ins require the holder's consent. Undelivered camera frames are
  not retained as a product history.
- SureSight does not perform biometrics, person identification, intruder
  identification, routine tracking, automated emergency dispatch, or spoken
  security announcements.
- SureSight provides factual notifications and is not an emergency-response
  service.
