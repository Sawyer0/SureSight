# Tasks

## 1. Static-Egress Ring Client & Device Sync (`packages/suresight_core/ring/`)

- [x] 1.1 Implement `RingSettings` (`pydantic-settings`) and `RingClient` in `packages/suresight_core/ring/client.py` with `User-Agent`, `Hardware_Id`, optional static-egress proxy transport, `get_ring_token(link_id)` bearer injection, bounded exponential backoff with jitter on transient `429`/`5xx`, and explicit `SureSightError` mapping for `406` and `401`/`403`.
- [x] 1.2 Implement device discovery and sync in `packages/suresight_core/ring/linking.py` (`/devices`, `/status`, `/configurations`), filtering out non-camera sensors from media targets, detecting `TAKE` via `e2e_encryption.enabled`, allocating `cam-*` via `refs.py`, and defaulting unknown `power_source` to `'battery'`. Verify against a mock Ring HTTP server + real Postgres in `pytest`.

## 2. Ring OAuth & Token Exchange (`services/api/`)

- [x] 2.1 Add expand-and-contract Alembic migration (`002_unclaimed_ring_tokens.py`) for `app.unclaimed_ring_tokens` and implement FastAPI routes in `services/api/routes/ring_oauth.py` for Token Exchange (`POST https://oauth.ring.com/oauth/token` within 60s -> `POST`/`PATCH /v1/accounts/me/app-integrations` -> `app.unclaimed_ring_tokens`), `/link` constant-time URL-safe Base64 nonce claim (writing `app.ring_links` and triggering device discovery), and 15-minute unclaimed token cleanup.
- [x] 2.2 Add `pytest` integration tests against real Postgres + mock Ring OAuth server covering happy-path linking, constant-time nonce mismatch rejection, expired 15-minute unclaimed cleanup, expired 60s code failure, and `invalid_grant` / broken link state.

## 3. Raw-Body HMAC Webhook Ingestion (`services/api/` & `services/worker/`)

- [x] 3.1 Implement `verify_ring_signature(raw_body: bytes, signature_header: str, signing_key: str)` and `ingest_ring_webhook` in `packages/suresight_core/ring/webhooks.py` using constant-time comparison, `meta.request_id` (or `sha256(raw_body)`) `UNIQUE(dedupe_key)` insert into `app.ring_webhook_events`, and atomic `app.worker_jobs` enqueue.
- [x] 3.2 Wire `POST /webhooks/ring` in `services/api/routes/ring_webhooks.py` reading raw request bytes before JSON parsing, returning HTTP `200` within `<1s` (`<5s` budget) and HTTP `401` on invalid signatures.
- [x] 3.3 Add the durable Ring media-session registry and register webhook follow-up job handlers in `services/worker/` (device status refresh, preserve `ring_link_lapsed` as a durable relink-notification job for the notification service, and `app_integration_removed` immediate token wipe + scheduled-job cancellation + active-session termination). Verify end-to-end with real-Postgres `pytest`, `ruff check .`, `ruff format --check .`, and `pyright`.
- [x] 4.1 Persist Ring integration completion in a dedicated worker job with the local `/link` transaction, retry PATCH failures under fenced leases, expose pending/completed state, and verify retry recovery against real Postgres and the mock Ring API.
