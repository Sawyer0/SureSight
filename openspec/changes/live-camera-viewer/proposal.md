# Proposal

## Why

Stage 3 can deliver a recent snapshot, but it cannot let an authorized member view a camera live. A short-lived, server-mediated viewer will provide that capability while keeping Ring credentials and live sessions under backend control.

## What Changes

- Add a browser live viewer that sends a video-only receive-only WebRTC offer to SureSight's backend.
- Proxy WHEP negotiation through the backend while the browser receives Ring's SDP answer and video directly over WebRTC; Ring credentials and session URLs stay server-side.
- Bind viewer links to the requesting member, role, home, and camera, rechecking current access before opening a stream.
- Resolve the camera against Ring's device inventory for each session; never accept device IDs from configuration or the browser.
- Notify the owner when a live look-in begins, allow explicit session close, and close Ring sessions at 30 seconds for battery cameras or 60 seconds for line-powered cameras.
- Preserve the existing `LIVE_VIEW_UNAVAILABLE` snapshot response whenever live setup or streaming fails.

## Capabilities

### New Capabilities
- `live-camera-viewing`: Secure, time-bounded live camera viewing for authorized home members.

### Modified Capabilities
- None.

## Impact

Affected areas include `services/api` browser-session routes and lifecycle, `services/mcp` camera checks and Ring inventory validation, `packages/suresight_core/vision` WHEP session handling, and `apps/web` camera viewing UI. No new dependency is expected; the repository already uses `aiortc` and `httpx` for WHEP capture.
