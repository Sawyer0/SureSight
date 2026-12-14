---
type: workflow
title: Camera and Vision Workflows
description: Traces camera authorization through recent-media capture, quality checks, optional visual analysis, live view, scheduled work, and delivery-only media storage.
tags: [camera, vision, privacy, live-view]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-14T02:36:22.277Z
sources:
  - id: openwiki-source-0e22f423f45eed93212d3bae
    resource: repo://apps/web/src/components/HomeView.tsx
  - id: openwiki-source-8b7f35bebaefde4ab3987124
    resource: repo://packages/suresight_core/alembic/versions/039_package_followup_caps.sql
  - id: openwiki-source-2ad9236fc39ea242156f9d34
    resource: repo://packages/suresight_core/vision/bedrock_vision.py
  - id: openwiki-source-373e7f60ebfc211c8402411c
    resource: repo://packages/suresight_core/vision/capture.py
  - id: openwiki-source-54d6bd3115f67564dffa7585
    resource: repo://packages/suresight_core/vision/media_store.py
  - id: openwiki-source-6916331a476d1ad325f7a310
    resource: repo://packages/suresight_core/vision/ring_watermark_mask.py
  - id: openwiki-source-75e2b9f53b5073cc37bd992a
    resource: repo://services/api/routes/camera_dashboard.py
  - id: openwiki-source-89c4f03f92480cc03d9bd847
    resource: repo://services/mcp/camera_check_tool.py
  - id: openwiki-source-5b97424a0debdd6e339d5d95
    resource: repo://services/worker/camera_dark.py
  - id: openwiki-source-3d3fead0d53cbae5c1d3f2c1
    resource: repo://services/worker/camera_executor.py
  - id: openwiki-source-7f37c9ac763d468e6292b5f2
    resource: repo://services/worker/event_visual_checks.py
  - id: openwiki-source-c217dd4aca4c6b85156280b9
    resource: repo://services/worker/package_watch_jobs.py
  - id: openwiki-source-4e22c07c013a0c9fef7bd799
    resource: repo://tests/test_vision_delivery.py
generated: { by: "codex", at: "2026-12-14T02:36:22.277Z" }
---

# Camera and Vision Workflows

Camera work crosses the MCP boundary, Ring media adapter, shared vision core,
and worker. Access is permission- and consent-gated. Undelivered frames remain
in memory; S3 storage is used only when an image or clip is being delivered to
a user.

## Question and scheduled camera work

The MCP camera tool resolves the holder's access and home context before
building a capture request. Ordinary looks try authorized recent Ring images,
event-history frames, and requested recorded video. If these sources have no
usable media, the executor attempts a live stream only when the configured
transport is marked verified. Event-triggered looks request the frame at the
provider event timestamp and do not fall back to a later frame or live capture.

Captured frames are processed in memory. Ring's stamped corner overlays are
masked before camera analysis; delivered snapshots retain Ring's original
stamp. OpenCV quality checks assess image usability, camera view, darkness, and
crop changes. If a question requires visual analysis, Bedrock is called only
when its feature setting is enabled. Its
system prompt limits the answer to visible, non-identifying scene details and
rejects identity, routine, intruder, security, or emergency claims. Scheduled
watches, nightly sweeps, package checks, and storm checks use durable worker
jobs and their own consent, scheduling, and resource limits.

For Ring `motion_detected` events, the worker preserves the provider's exact
`event_type` and optional `event_subtype` on queued jobs. In package watching,
`package_delivery` opens Package Waiting directly. `other_motion` and `vehicle`
are skipped; `human`, plain motion, and unknown subtypes continue through the
normal gated doorstep look. Unknown subtype values are logged for later
mapping. Motion-triggered looks have a 60-second per-camera cooldown. A look
must pass image-quality checks and show a
localized, object-sized change in the configured crop after global light
compensation before Nova Lite classifies it. Unchanged crops do not call the
model, and unclear or low-quality results do not clear a waiting package. Two
consecutive definite `NO_PACKAGE` classifications are required to close
Package Waiting. While a package is waiting, each motion-ended event can
reserve one of at most three follow-up pairs for that incident: one look at
motion end and a second look about 30 seconds later. Each look outcome is
recorded on its durable worker job. Battery-specific monitoring remains off by
default; the daily battery look cap applies if that capability is enabled.

Per-camera human and vehicle visual checks remain behind flags. At dispatch,
the worker rechecks the feature setting, active look-in consent, media
eligibility, and permitted recipients. A check uses a fixed question and accepts only
`PRESENT`, `NOT_PRESENT`, or `UNCLEAR`; notifications identify the camera and
event time. The scene prompt and answer guard exclude identity, occupancy,
routine, intruder, security, and emergency claims.

Camera-health signals share deterministic, deduplicated quality observations
from camera work. Confirmed offline, blocked or changed view, and explicit
darkness update camera health and condition alerts; a camera needing light is
shown in dashboard status. Unconfirmed results do not create a confirmed fault.

## Live view and media delivery

Browser live view uses a short-lived ticket bound to a member and camera. The
API verifies the ticket and creates a bounded WebRTC session; session records
and expiry/stop routes handle cleanup. A delivery snapshot can be referenced by
a signed ticket URL, but does not turn the live-view session into a general
media capability.

`MediaStore` accepts only non-empty JPEG or MP4 media explicitly stored for
delivery. It generates a short-lived signed URL and applies the configured
30-day retention lifecycle. The vision answer path itself does not persist the
raw frame.

## Tests and external limits

`tests/test_vision_pipeline.py` checks frame-source fallback and rejects live
transport while unverified. `tests/test_vision_delivery.py` checks feature
gating, non-biometric prompt content, and delivery-only storage. Camera tool
and worker tests cover authorization, live-view tickets, and scheduled job
behavior.

Ring transport timing, battery behavior, and provider media error behavior
remain unverified on hardware. See [Ring Integration](../integrations/ring.md),
[Persistence and Authorization](../architecture/persistence.md), and
[Alexa Integrations](../integrations/alexa.md) for neighboring boundaries.
