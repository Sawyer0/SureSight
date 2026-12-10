# Tasks

## 1. Signed Viewer Links

- [x] 1.1 Add a shared live-view ticket format and required API/MCP signing-key settings; verify expiry, member/role/home/camera binding, and signature rejection with unit tests, and add the placeholder to `.env.example`.
- [ ] 1.2 Change `camera_check` with no question to return a short-lived viewer-page link bound to the verified caller and selected camera while preserving the snapshot result; verify authorization, notification, inventory failure, and snapshot fallback in Postgres-backed tests.

## 2. Durable Ring Sessions

- [x] 2.1 Add an Alembic migration for single-use live-view tickets and durable live-session records, including least-privilege grants and downgrade behavior; verify with real Postgres migration tests.
- [ ] 2.2 Implement session persistence and expiry cleanup that DELETEs the exact stored Ring Location, including the query string; verify stop, expiry, retry, and restart recovery behavior against Postgres and a fake Ring endpoint.

## 3. API WHEP Endpoints

- [ ] 3.1 Implement `POST /v1/live/{camera_id}/sessions` to authenticate the browser cookie, consume the bound ticket, recheck current role/consent/pause state, resolve the camera through Ring's live device list, reject audio offers, proxy SDP to Ring, persist Location, and return only Ring's answer plus SureSight session ID; verify success and denial paths with API and Ring fakes.
- [ ] 3.2 Implement `DELETE /v1/live/sessions/{session_id}` for the authenticated ticket owner and cap timer behavior at 30 seconds battery / 60 seconds line-powered; verify exact full-Location deletion, unauthorized close rejection, and idempotent cleanup.

## 4. Browser Viewer

- [ ] 4.1 Add the `/live/{link_token}` viewer with video-only `recvonly` offer, completed ICE gathering, SDP POST, answer playback, cap countdown, stop/page-close cleanup, and snapshot-on-failure UI; verify accessibility and behavior with web component tests.
- [ ] 4.2 Connect the `camera_check` result to the viewer link and cover the signed link to live video flow plus snapshot fallback in Playwright; verify mobile and desktop viewports.

## 5. Integration Verification

- [ ] 5.1 Verify the Playground WHEP flow with a fresh token and Ring-returned device ID, confirm frames arrive, and confirm the backend DELETEs the exact full Location; record the command outcome without printing credentials.
- [ ] 5.2 Run the applicable Python, real-Postgres, web, and migration gates and confirm all live-camera-viewing scenarios pass; report any kit-only behavior that remains unverified.
