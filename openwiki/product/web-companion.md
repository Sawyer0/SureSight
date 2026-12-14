---
type: product-surface
title: Web Companion
description: Maps the Next.js companion views to the authenticated API operations for home status, account access, settings, confirmations, consent, notifications, and live camera sessions.
tags: [web, nextjs, ui, api]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-14T00:34:45.898Z
sources:
  - id: openwiki-source-0e22f423f45eed93212d3bae
    resource: repo://apps/web/src/components/HomeView.tsx
  - id: openwiki-source-1cb513d6550aa420690a8d0e
    resource: repo://apps/web/src/components/LiveCameraView.tsx
  - id: openwiki-source-ac9b852a2fa621958d429bb8
    resource: repo://apps/web/src/lib/api.ts
  - id: openwiki-source-46a42bcd85e5a5342c14d8d1
    resource: repo://services/api/routes/chat.py
generated: { by: "codex", at: "2026-12-14T00:34:45.898Z" }
---

# Web Companion

`apps/web` is a Next.js and React client for the account holder. The home page
shows camera snapshots, capture times, health badges, Package Waiting, and
single-camera live view. Setup and account views handle Ring connection,
camera selection, consent, settings, and account deletion.

## API client and identity

`apps/web/src/lib/api.ts` centralizes browser requests and validates responses
with Zod schemas. It requires `NEXT_PUBLIC_SURESIGHT_API_URL`, requires HTTPS
outside localhost, and sends browser credentials for session-authenticated
requests. API errors are surfaced with their HTTP status for view-level
handling.

The browser supplies requested resource IDs and action data, but the API derives
user identity from the verified holder session. Account deletion requires the
holder to review the deletion scope and type `DELETE MY DATA`; the API sends a
confirmation email after completion.

## Camera views

Each camera tile shows its latest snapshot, captured time when available, and
status badge. Selecting a tile opens that camera's detail and Live action. The
browser uses a short-lived ticket and receive-only WebRTC connection, shows a
countdown, and requests server cleanup when the session ends. Ring 503 responses
are presented as offline. The UI states that live views appear in the user's
Ring history; the dashboard does not offer a live multi-camera grid.

Setup uses the Ring camera candidates returned by the API, which filters out
devices without clear video capability and cameras without subscription
coverage. Package wait duration is configurable by the holder. Consent and
camera settings use dedicated API routes.

## UI verification

Component tests live beside the corresponding components, including home,
live camera, package setup, and virtual-sensor consent views. The web package
defines lint, typecheck, build, Vitest, and Playwright commands. See
[Camera and Vision Workflows](../workflows/camera-vision.md) and
[Runtime Architecture](../architecture/runtime.md) for the server-side
contracts.
