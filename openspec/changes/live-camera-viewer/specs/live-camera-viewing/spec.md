# Spec Delta

## Purpose

This capability lets a currently authorized home member view a Ring camera live through a short-lived SureSight link, while keeping Ring credentials private and bounding every upstream session.

## ADDED Requirements

### Requirement: Live viewing requires current home authorization
The system SHALL bind each live-view link to the verified member, role, home, and camera, and SHALL recheck current membership, role, look-in consent, and pause state before opening the stream.

#### Scenario: Authorized member opens a live-view link
- **WHEN** the signed-in member opens an unexpired link for a home and camera they may view
- **THEN** the backend revalidates that member's active membership, current role, look-in consent, and unpaused home state before creating a Ring session

#### Scenario: Access changes before a link is used
- **WHEN** the member is removed, downgraded, loses look-in permission, or the home pauses look-in after link issuance
- **THEN** the backend refuses the live session and does not contact Ring

#### Scenario: Link is expired or bound to another member
- **WHEN** an expired link or a link issued to a different signed-in member is presented
- **THEN** the backend refuses the request without exposing camera or Ring credentials

### Requirement: Browser negotiation is proxied without Ring credentials
The system SHALL proxy the browser's video-only receive-only SDP offer to Ring's WHEP endpoint and return Ring's SDP answer without sending a Ring bearer token or Ring session URL to the browser.

#### Scenario: Browser requests a live stream
- **WHEN** an authorized browser submits a video-only receive-only offer
- **THEN** the backend negotiates the Ring WHEP session, returns its SDP answer and SureSight session ID, and withholds Ring authorization headers and Location URL while the browser receives video over WebRTC

#### Scenario: Browser submits audio or malformed offer
- **WHEN** a browser submits an offer containing an audio media section or invalid session data
- **THEN** the backend rejects it before opening a Ring session

### Requirement: Camera identity comes from Ring inventory
The system SHALL obtain camera identities from Ring's device-list response for each live session and SHALL open a stream only when the selected home camera's canonical Ring ID is present in that inventory.

#### Scenario: Selected camera appears in Ring inventory
- **WHEN** the selected home camera's stored canonical ID appears in the current Ring device list
- **THEN** the backend uses the ID returned by that device list to open the WHEP session

#### Scenario: Selected camera is absent from Ring inventory
- **WHEN** Ring's device list does not contain the selected home camera
- **THEN** the backend refuses live setup and the caller receives the existing snapshot fallback

### Requirement: Live sessions are bounded and explicitly closed
The system SHALL save each accepted Ring Location URL server-side, stop battery-camera sessions within 30 seconds and line-powered-camera sessions within 60 seconds, and SHALL DELETE each session using the complete Location URL exactly as Ring returned it.

#### Scenario: Member closes a live session
- **WHEN** the session owner requests close or the viewer page closes
- **THEN** the backend deletes the Ring session using its stored full Location URL and marks the SureSight session closed

#### Scenario: Ring session reaches its power-specific cap
- **WHEN** a live session reaches 30 seconds for a battery camera or 60 seconds for a line-powered camera
- **THEN** the backend ends browser delivery and sends DELETE to the exact full Ring Location URL, including its query string

#### Scenario: Ring session negotiation fails after returning Location
- **WHEN** Ring returns a valid session Location but later negotiation or relay fails
- **THEN** the backend sends DELETE to that exact full Location URL and does not disclose it to the browser

### Requirement: Owner is notified when live viewing begins
The system SHALL send the configured generic look-in notice to the owner when an authorized member begins a live camera session.

#### Scenario: Live look-in starts
- **WHEN** the backend is about to establish a Ring live session for a non-owner member
- **THEN** it records and attempts the owner notice through the existing delivery path before exposing live video

### Requirement: Live links are short-lived and single-use
The system SHALL issue links that are bound to the requesting member, role, home, and camera, expire within a few minutes, and can be consumed only once.

#### Scenario: Link is consumed
- **WHEN** the bound member starts a live session with a valid link
- **THEN** the backend atomically marks the link used and rejects any later attempt to reuse it

#### Scenario: Link expires before use
- **WHEN** the member attempts to use a link after its expiry
- **THEN** the backend rejects it without opening a Ring session

### Requirement: Snapshot remains the live-view fallback
The system SHALL retain the current snapshot fallback when live-view setup or streaming is unavailable.

#### Scenario: Live setup or relay fails
- **WHEN** a live session cannot be created, the camera is unavailable, or the relay fails
- **THEN** `camera_check` returns the existing `LIVE_VIEW_UNAVAILABLE` result with its short-lived snapshot media URL when a snapshot is available
