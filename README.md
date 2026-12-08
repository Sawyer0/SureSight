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
│   └── web/                    # Next.js 15 + React 18: companion UI, /link, /confirm/<id> only
├── packages/
│   └── suresight_core/         # Single rulebook: domain, authz, ring, vision, db, alembic, changes, jobs
├── services/
│   ├── api/                    # FastAPI: Ring OAuth/HMAC webhooks, Billing webhooks, /alexa, REST/SSE
│   ├── mcp/                    # FastMCP (Streamable HTTP, internal only): 7 role-filtered tools
│   ├── agent/                  # LangGraph host (langchain.mcp + Bedrock + Postgres checkpointer)
│   └── worker/                 # Plain Python: SKIP LOCKED jobs, timers, watches, sweeps, storm, expiry
├── evals/                      # 29+ role-scoped evals + suresight-mcp-tools.json contract lock
├── docs/                       # Product brief, MCP tool spec, architecture, and quality rulebooks
├── openspec/                   # OpenSpec specifications, designs, and task plans
└── docker-compose.yml          # Local Postgres + all 5 services + mock Ring
```

See [docs/concepts_brief.md](docs/concepts_brief.md) and [docs/architecture.md](docs/architecture.md) for full details.

---

## 3. Core Engineering Invariants

- **Human confirmation is mandatory:** The agent never approves its own changes; `app.change_log.confirmation_id` (`UNIQUE`) guarantees at-most-once mutation.
- **Identity is verified at the FastMCP boundary:** Signed session header tokens are re-checked against `app.members` at both tool start and resume; `home_read` connects as read-only `suresight_ro`.
- **Single Ring token refresh lock:** Every caller routes through `get_ring_token(link_id)` (`SELECT ... FOR UPDATE` on `app.ring_links`).
- **Postgres-backed durability (no SQS/Lambda/DynamoDB):** `app.worker_jobs` uses `FOR UPDATE SKIP LOCKED` with lease fencing, bounded `ffmpeg` concurrency, and idempotency keys.
- **Privacy & non-emergency bounds:** Frames stay in memory; only delivered frames land in S3 (30-day TTL, 10-minute signed URLs). No facial recognition, no intruder claims, no automated 911 dispatch.

---

## 4. Development & Verification

> **Note:** Repository scaffolding (`pyproject.toml`, `packages/suresight_core/`, `services/`, `apps/web/`) is scheduled in Stage 1 via `openspec/changes/stage1-core-and-fastmcp-boundary/tasks.md`. Once scaffolded, run:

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
```
