---
type: product-surface
title: Web Companion
description: Maps the Next.js companion views to the authenticated API operations for home status, account access, settings, confirmations, consent, notifications, and live camera sessions.
tags: [web, nextjs, ui, api]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-12T15:04:47.104Z
sources:
  - id: openwiki-source-24482296911ab2a07271592a
    resource: repo://apps/web/src/components/ConfirmationView.tsx
  - id: openwiki-source-1cb513d6550aa420690a8d0e
    resource: repo://apps/web/src/components/LiveCameraView.tsx
  - id: openwiki-source-05f5675e9bc48a25a75cbcb5
    resource: repo://apps/web/src/components/VirtualSensorConsent.tsx
  - id: openwiki-source-ac9b852a2fa621958d429bb8
    resource: repo://apps/web/src/lib/api.ts
  - id: openwiki-source-46a42bcd85e5a5342c14d8d1
    resource: repo://services/api/routes/chat.py
  - id: openwiki-source-0dd8715cac5772b2a7ab0034
    resource: repo://services/api/routes/email_auth.py
generated: { by: "codex", at: "2026-12-12T15:04:47.104Z" }
---

# Web Companion

`apps/web` is a Next.js and React client for household members. The home page
composes the home status view; dedicated components handle login and account
actions, settings, pending confirmations, push notifications, virtual-sensor
consent, package-watch setup, and live camera sessions.

## API client and identity

`apps/web/src/lib/api.ts` centralizes browser requests and validates responses
with Zod schemas. It requires `NEXT_PUBLIC_SURESIGHT_API_URL`, requires HTTPS
outside localhost, and sends browser credentials for session-authenticated
requests. API errors are surfaced with their HTTP status for view-level
handling.

The browser supplies requested resource IDs and action data, but the API derives
user identity from the verified session. For example, the chat route uses the
session user and resolves the active membership before constructing an agent
request. The confirmation view loads a pending request and offers accept or
decline actions; the API checks that the authenticated person is an authorized
approver.

## Camera views

The live-camera view accepts a short-lived ticket, creates a receive-only WebRTC
connection, and sends its SDP offer to the API with the ticket. It closes the
session when the view ends and requests server cleanup. If the browser cannot
complete cleanup, server-side expiry is the backstop. A trusted delivered
snapshot URL can be rendered separately when the ticket includes one.

Camera setup and consent views call dedicated API routes. Requested changes to
camera sensor configuration enter the confirmation flow; the client does not
apply those settings directly.

The virtual-sensor consent panel checks the membership's independent
`is_person_at_home` field. The `/auth/me` response includes that flag alongside
the access-level role, so a resident who is a `holder`, `manager`, or
`circle_member` can be recognized without inventing a separate role value.

## UI verification

Component tests live beside the corresponding components, including home,
confirmation, live camera, package-watch setup, and virtual-sensor consent
views. The web package defines lint, typecheck, build, Vitest, and Playwright
commands. See [Verified Change Approval](../workflows/change-approval.md),
[Camera and Vision Workflows](../workflows/camera-vision.md), and
[Runtime Architecture](../architecture/runtime.md) for the server-side
contracts.
