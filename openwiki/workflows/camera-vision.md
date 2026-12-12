---
type: workflow
title: Camera and Vision Workflows
description: Traces camera authorization through recent-media capture, quality checks, optional visual analysis, live view, scheduled work, and delivery-only media storage.
tags: [camera, vision, privacy, live-view]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-11T18:50:29.981Z
sources:
  - id: openwiki-source-2ad9236fc39ea242156f9d34
    resource: repo://packages/suresight_core/vision/bedrock_vision.py
  - id: openwiki-source-373e7f60ebfc211c8402411c
    resource: repo://packages/suresight_core/vision/capture.py
  - id: openwiki-source-54d6bd3115f67564dffa7585
    resource: repo://packages/suresight_core/vision/media_store.py
  - id: openwiki-source-3d3fead0d53cbae5c1d3f2c1
    resource: repo://services/worker/camera_executor.py
  - id: openwiki-source-4e22c07c013a0c9fef7bd799
    resource: repo://tests/test_vision_delivery.py
  - id: openwiki-source-7453b8c21404356280ba8cf9
    resource: repo://tests/test_vision_pipeline.py
generated: { by: "codex", at: "2026-12-11T18:50:29.981Z" }
---

# Camera and Vision Workflows

Camera work crosses the MCP boundary, Ring media adapter, shared vision core,
and worker. Access is permission- and consent-gated. Undelivered frames remain
in memory; S3 storage is used only when an image or clip is being delivered to
a user.

## Question and scheduled camera work

The MCP camera tool resolves the caller's access and home context before
building a capture request. The executor first tries authorized recent Ring
images, event-history frames, and requested recorded video. Only when these
sources have no usable media does it attempt a live stream, and the configured
RTSPS or WHEP transport must be explicitly marked verified. Until Ring kit
verification is recorded, this path returns a clear unavailable result.

Captured frames pass through in-memory OpenCV quality checks for image
usability, camera view, and crop changes. If a question requires visual
analysis, Bedrock is called only when its feature setting is enabled. Its
system prompt limits the answer to visible, non-identifying scene details and
rejects identity, routine, intruder, security, or emergency claims. Scheduled
watches, nightly sweeps, package checks, and storm checks use durable worker
jobs and their own consent, scheduling, and resource limits.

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
