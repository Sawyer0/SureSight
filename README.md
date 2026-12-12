# SureSight

**Daily check-in, camera health, and consent-gated visual reassurance for independent older adults and their trusted circle.**

SureSight V1 is a $9.99/month per-location Ring Appstore application by Blind Spot Labs (7-day auto-converting trial), targeting mid-February 2027 certification ahead of the March 1 – May 1, 2027 Ring App Challenge.

---

## 1. What SureSight Does

1. **Daily Check-Ins & Circle Escalation:** The person at home receives a daily check-in prompt via Alexa Reminders API, text, or push and confirms with `"Alexa, tell SureSight I'm okay"`, a one-tap link, or SMS. Missed check-ins (`wait_minutes`, default 30) escalate deterministically through ranked circle members (`app.emergencies`).
2. **Consent-Gated Camera Q&A (`camera_check`) & Health Checks:** Family members with look-in consent ask natural-language questions (*"Is the garage closed?"*, *"Is the package there?"*), run scheduled **watches** (capped at 12/day on battery cameras), receive **nightly sweeps**, and get **storm checks** (`api.weather.gov`, max once per 6 hours). Frames pass through `ffmpeg` -> in-memory OpenCV lens/crop-diff checks -> feature-flagged Amazon Nova Lite on Bedrock, with zero raw-frame persistence and zero facial recognition or intruder claims.
3. **Explicit Confirmation Before Every Change:** Settings, schedules, watches, media sharing, and memberships route through `change` -> `app.pending_confirmations` -> `/confirm/<id>` or verified SMS confirmation before anything is written to `app.change_log`.

---

## 2. Architecture & Repository Layout

Built as one monorepo with a shared Python 3.12 core (`uv`), a thin Next.js 15 UI, FastAPI ingress, a separate FastMCP enforcement boundary, LangGraph agent host, and a plain Python worker on Neon Postgres and S3:

```text
suresight/
├── apps/
│   └── web/                    # Next.js 15 + React 19 companion UI and live-view route
├── packages/
│   └── suresight_core/         # Single rulebook: domain, authz, ring, vision, db, alembic, changes, jobs
├── services/
│   ├── api/                    # FastAPI: Ring OAuth/HMAC webhooks, Billing webhooks, /alexa, REST/SSE
│   ├── mcp/                    # FastMCP (Streamable HTTP, internal only): 7 role-filtered tools
│   ├── agent/                  # LangGraph host (langchain.mcp + Bedrock + Postgres checkpointer)
│   └── worker/                 # Plain Python: SKIP LOCKED jobs, timers, watches, sweeps, storm, expiry
├── evals/                      # MCP tool contract lock
├── docs/                       # Product brief, MCP tool spec, architecture, and quality rulebooks
├── openspec/                   # OpenSpec specifications, designs, and task plans
└── docker-compose.yml          # Local Postgres + API, MCP, agent, worker, and mock Ring
```

See [docs/concepts_brief.md](docs/concepts_brief.md) and [docs/architecture.md](docs/architecture.md) for full details.
The web app runs separately; `docker-compose.web-e2e.yml` provides its test API
and Postgres services.

---

## 3. Product and safety boundaries

See [the product brief](docs/concepts_brief.md) for roles, user-visible
workflows, and safety bounds. Active OpenSpec scenarios define behavioral
acceptance, and tests name the requirement they enforce.

### Recorded camera media

Accepted holders and members with the person-at-home flag can request recorded
snapshots or clips only when the matching home photo or clip sharing setting
is enabled. Managers and circle members without the resident flag also need
their own `can_look_in` grant. An active emergency does not bypass these
sharing and access checks.

### Personal consent and camera preferences

An accepted member with the person-at-home flag can give, pause, or revoke
their own look-in and virtual-sensor consent. They can also change their own
camera-view preferences, including Package Watch enablement, its crop, and a
camera's solar classification. These personal choices are applied and
recorded for the member without another person's approval. The flag does not
let a member assign themselves an access level or the person-at-home flag.
Package Waiting is a camera-derived Alexa sensor, not a physical Ring sensor.

Invites and access grants use a separate approval check: a different accepted
holder or manager must approve them. A second session or channel for the same
user does not count as a different approver.

---

## 4. Development & Verification

Run the local checks from the repository root, then the web checks from
`apps/web/`:

Before starting the Compose stack, run
`uv run python scripts/ensure_live_view_signing_key.py`. The script creates
`.env` from `.env.example` when needed and generates a local live-view signing
key without printing it. It preserves any signing key already configured.

```bash
# Python core & services (uv, Python >= 3.12)
uv sync --extra dev
uv run ruff check .
uv run ruff format --check .
uv run pyright
uv run pytest -v --tb=short

# Database migrations (against direct Postgres URL)
uv run alembic upgrade head
uv run alembic downgrade -1
uv run alembic upgrade head

# Companion web UI (from apps/web/)
npm run typecheck
npm run lint
npm run build
npm run test
npm run e2e
```

The repo-level Python tests include Postgres integration tests. Start the
Postgres service from `docker-compose.yml` before running the full suite.
