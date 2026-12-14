# SureSight

SureSight V1 gives a Ring account holder a camera health dashboard, short,
single-camera live views, and Alexa camera checks. The companion UI does not
provide check-in escalation or multi-role circle workflows.

## Product behavior

- The signed-in Ring account holder sees cameras with current Ring coverage,
  their latest snapshot delivered through SureSight, the snapshot capture
  time, and a camera status badge. A snapshot delivered through SureSight can
  remain available to the dashboard for up to 30 days.
- Selecting a camera shows its snapshot and offers a single-camera live view in
  the browser through Ring WHEP. Battery camera views are capped at 30 seconds;
  wired camera views are capped at 60 seconds. The browser shows the remaining
  time and closes the view at the limit. Ring records live views in the user's
  Ring history. SureSight does not display a live multi-camera grid.
- The holder can configure Alexa virtual-sensor consent and Package Waiting
  camera settings. Consent changes require the holder to be physically at
  home. Package settings require an Alexa sensor consent and a doorstep crop
  before monitoring can be enabled.
- V1 is single-holder: sign-in uses email, and check-in schedules, emergency
  escalation, SMS alerts or actions, circle invitations, manager/resident roles,
  and second-person setting approvals are not available.
- Alexa answers whether all cameras are watching, which camera needs attention,
  and whether a package is waiting.
- The verified account holder can delete their own SureSight data through
  `DELETE /account` after reviewing the deletion details and entering
  `DELETE MY DATA`. There is no second-person approval. Deletion removes home
  records, agent checkpoints, and stored media, revokes sessions, attempts to
  unlink Ring, and sends a confirmation email. If Ring unlinking cannot be
  completed, the response directs the holder to remove SureSight from the Ring
  Appstore's linked apps. It does not delete the Ring account.

## Architecture

The repository contains a Python core, FastAPI ingress, a FastMCP service, an
agent host, a durable worker, and a Next.js companion web app:

```text
suresight/
├── apps/web/                # Companion UI and browser live-view component
├── packages/suresight_core/ # Domain, authorization, Ring, vision, DB, and jobs
├── services/api/             # Authentication, Ring, Alexa, account, and camera routes
├── services/mcp/             # Internal tools: home_read, media_get, camera_check
├── services/agent/           # LangGraph host
├── services/worker/          # Durable jobs and live-session cleanup
├── evals/                    # MCP tool contract
└── ops/                      # Deployment and observability configuration
```

### Camera routes

- `GET /homes/{home_id}/camera-dashboard` returns covered cameras, current
  status, and a short-lived URL for the latest delivered snapshot.
- `POST /homes/{home_id}/cameras/{device_id}/snapshot` retrieves and delivers
  that covered camera's latest available Ring snapshot to the signed-in holder.
- `POST /homes/{home_id}/cameras/{device_id}/live-ticket` creates a
  single-use, account-holder ticket for one camera.
- `POST /v1/live/{camera_id}/sessions` negotiates a browser WHEP session. The
  server enforces the power-source time limit and treats Ring's HTTP 503 as
  offline. The corresponding stop route closes the Ring session; a durable
  expiry loop is the cleanup backstop.
- Package Watch settings are requested through Change Assistant. The system
  selects an analysis region automatically and uses the full frame when it
  cannot find a clear changed region.

The web app runs separately from the API. `docker-compose.web-e2e.yml` provides
its test API and Postgres services.

## Development and verification

Install the locked development dependencies with
`uv sync --locked --extra dev`. Before starting the Compose stack, run
`uv run python scripts/ensure_live_view_signing_key.py`; it generates a local
signing key without printing it and preserves an existing configured key.

```bash
uv run ruff check .
uv run ruff format --check .
uv run pyright

# Run an explicit non-database test module directly.
uv run pytest -v --tb=short tests/test_vision_pipeline.py

# Database integration tests use the repository's disposable-database harness.
SURESIGHT_TEST_POSTGRES_HOST=127.0.0.1 \
SURESIGHT_TEST_POSTGRES_PORT=5432 \
uv run python scripts/run_tier1_gate.py

# Web checks (from apps/web/)
npm run typecheck
npm run lint
npm run build
npm run test
npm run e2e
```

Do not run migration round trips against a populated application database. Use
the disposable database created by the repository harness for migration tests.
