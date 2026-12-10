# Design

## Context

See proposal.md for motivation and specs/live-camera-viewing/spec.md for observable requirements. `camera_check` already verifies role and consent, notifies the resident, rate-limits calls, and can return a short-lived snapshot. `receive_whep_frames` is a finite capture function that closes after a few frames; it is not a live relay. The API authenticates browser cookies and owns Ring settings, while MCP owns the camera tool and its Ring-aware runtime.

## Goals / Non-Goals

**Goals:** Proxy browser-to-Ring WebRTC signaling through the API, with current membership checks and bounded, recoverable cleanup.

**Non-Goals:** Persisting live video, recording sessions, audio, extending Ring session limits, or replacing the snapshot path.

## Decisions

- **Signed handoff from MCP to API:** `camera_check` creates a short-lived, single-use signed ticket containing home, member, role, database camera ID, and a nonce. MCP and API validate it with a dedicated shared live-view signing key; the API atomically consumes its nonce in Postgres. The viewer page also requires the verified SureSight cookie and the ticket's member. The Ring bearer token and Location remain server-side.
- **Browser-to-Ring signaling:** The browser creates a video-only `recvonly` offer, completes ICE gathering using the configured STUN server, and POSTs the raw SDP to `/v1/live/{camera_id}/sessions`. The API validates the ticket and current database access, builds a Ring client from the active link, obtains Ring's current device inventory, and matches the stored camera ID. It posts the offer to Ring WHEP and returns Ring's SDP answer plus a SureSight session ID. Ring's ICE media flows directly to the browser; the browser never sees Ring's token or session Location. Audio m-lines are rejected.
- **Durable session lifecycle:** A Postgres record stores the session owner, camera, active Ring link, full validated Location URL, state, and close deadline. The viewer calls `DELETE /v1/live/sessions/{session_id}` when stopped or closed. An API timer closes at the camera cap, and a worker expiry sweep recovers overdue sessions after process restarts. Every DELETE uses the exact Ring Location value including its query string.
- **Access and notices:** Reuse MCP camera eligibility, consent, pause, notification, and quota rules when issuing a link; repeat membership, role, consent, and pause checks in the API immediately before Ring access. Notify the owner before returning the viewer link through the existing notification delivery path.
- **Failure behavior:** Link issuance or stream setup failure preserves the current `LIVE_VIEW_UNAVAILABLE` snapshot response. The viewer surface displays a clear unavailable state and the snapshot if present.
- **No new runtime package:** Reuse pinned aiortc, OpenCV, and httpx dependencies. Use a request-scoped relay rather than a module-level session dictionary.

## Risks / Trade-offs

- [Ticket copied before use] → Bind it to member and role, expire it quickly, compare against the authenticated cookie, and recheck all database authorization immediately before connecting.
- [API or worker restarts during an active session] → Persist session cleanup data and deadline in Postgres; the expiry sweep retries cleanup after restart.
- [Ring WHEP behavior differs between Playground and kit] → Validate against the provided Playground flow and keep snapshot fallback on errors; report kit-specific behavior as unverified.
- [Shared signing key must reach API and MCP] → Add a dedicated required setting and example placeholder; never reuse or expose Ring's access token.

## Migration Plan

Add the live-session table and grants before deploying API and MCP. Configure the same dedicated live-view signing key in both services, then deploy the web UI. The worker expiry sweep handles sessions left active during API downtime. If the feature is rolled back, old `camera_check` clients continue receiving the snapshot fallback.
