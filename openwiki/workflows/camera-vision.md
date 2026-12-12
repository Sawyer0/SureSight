---
type: workflow
title: Camera and Vision Workflows
description: Traces camera authorization through recent-media capture, quality checks, optional visual analysis, live view, scheduled work, and delivery-only media storage.
tags: [camera, vision, privacy, live-view]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-12T16:36:57.048Z
sources:
  - id: openwiki-source-2ad9236fc39ea242156f9d34
    resource: repo://packages/suresight_core/vision/bedrock_vision.py
  - id: openwiki-source-373e7f60ebfc211c8402411c
    resource: repo://packages/suresight_core/vision/capture.py
  - id: openwiki-source-54d6bd3115f67564dffa7585
    resource: repo://packages/suresight_core/vision/media_store.py
  - id: openwiki-source-89c4f03f92480cc03d9bd847
    resource: repo://services/mcp/camera_check_tool.py
  - id: openwiki-source-3d3fead0d53cbae5c1d3f2c1
    resource: repo://services/worker/camera_executor.py
  - id: openwiki-source-7f37c9ac763d468e6292b5f2
    resource: repo://services/worker/event_visual_checks.py
  - id: openwiki-source-c217dd4aca4c6b85156280b9
    resource: repo://services/worker/package_watch_jobs.py
  - id: openwiki-source-c72fe7666b876fb3c467bbc6
    resource: repo://tests/test_mcp_camera_tool_units.py
  - id: openwiki-source-1da183e643c4daa13baa2ea3
    resource: repo://tests/test_package_watch_jobs.py
  - id: openwiki-source-4e22c07c013a0c9fef7bd799
    resource: repo://tests/test_vision_delivery.py
  - id: openwiki-source-7453b8c21404356280ba8cf9
    resource: repo://tests/test_vision_pipeline.py
  - id: openwiki-source-c8a9988b6d75896d9b9a89d2
    resource: repo://tests/test_worker_camera_executor.py
generated: { by: "codex", at: "2026-12-12T15:04:47.104Z" }
---

# Camera and Vision Workflows

Camera work crosses the MCP boundary, Ring media adapter, shared vision core,
and worker. Access is permission- and consent-gated. Undelivered frames remain
in memory; S3 storage is used only when an image or clip is being delivered to
a user.

## Question and scheduled camera work

The MCP camera tool resolves the caller's access and home context before
building a capture request. Ordinary looks try authorized recent Ring images,
event-history frames, and requested recorded video. Only when these sources
have no usable media does the executor attempt a live stream, and the
configured RTSPS or WHEP transport must be explicitly marked verified. Until
Ring kit verification is recorded, this path returns a clear unavailable
result. Event-triggered looks request only the frame at the provider event
timestamp and do not fall back to a later frame or live capture. This timestamp
association is an integration assumption pending hardware verification.

Captured frames pass through in-memory OpenCV quality checks for image
usability, camera view, and crop changes. If a question requires visual
analysis, Bedrock is called only when its feature setting is enabled. Its
system prompt limits the answer to visible, non-identifying scene details and
rejects identity, routine, intruder, security, or emergency claims. Scheduled
watches, nightly sweeps, package checks, and storm checks use durable worker
jobs and their own consent, scheduling, and resource limits.

For Ring `motion_detected` events, the worker preserves the provider's exact
`event_type` and optional `event_subtype` on queued jobs. In package watching,
`package_delivery` opens Package Waiting directly. `other_motion` and `vehicle`
are skipped; `human`, plain motion, and unknown subtypes continue through the
normal gated doorstep look. Unknown subtype values are logged for later
mapping. Motion-triggered looks have a 60-second per-camera cooldown and the
battery daily look cap. A look must pass image-quality checks and show a
localized, object-sized change in the configured crop after global light
compensation before Nova Lite classifies it. Unchanged crops do not call the
model, and unclear or low-quality results do not clear a waiting package. Two
consecutive definite `NO_PACKAGE` classifications are required to close
Package Waiting.

Per-camera human and vehicle visual checks are opt-in change settings that
require approval from a different authorized person. At dispatch, the worker
rechecks the feature setting, active look-in consent, media eligibility, and
permitted recipients. A check uses a fixed question and accepts only
`PRESENT`, `NOT_PRESENT`, or `UNCLEAR`; notifications identify the camera and
event time. The scene prompt and answer guard exclude identity, occupancy,
routine, intruder, security, and emergency claims.

Camera-health signals share deterministic quality observations from camera
work, including scheduled nightly sweeps for cameras with checks enabled. OpenCV
quality outcomes update camera-health and Alexa sensor state without requiring
nightly checks to be enabled. Repeated `CAMERA_CANT_SEE` or `CAMERA_MOVED`
nightly outcomes can create a camera-dark check-in when check-in consent is
active; explicit darkness can also update the camera-needs-light sensor.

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
