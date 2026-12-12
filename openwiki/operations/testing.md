---
type: operations
title: Testing and Operations
description: Maps repository test and CI gates, disposable migration verification, MCP contract inspection, service health checks, and operational runbooks.
tags: [testing, ci, operations, migrations]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-12T16:36:57.048Z
sources:
  - id: openwiki-source-1bf8fe1675aaa5b52be51aeb
    resource: repo://.github/workflows/tier1-pr.yml
  - id: openwiki-source-215a76bbbbfd53173c1c9195
    resource: repo://docs/runbook.md
  - id: openwiki-source-accbac3cc1b256d392471f32
    resource: repo://scripts/check_staging_inspector.py
  - id: openwiki-source-7e3a70205c3e91f6f87b9e56
    resource: repo://scripts/run_migration_cycle.py
  - id: openwiki-source-54a09d7da5032f2092c43445
    resource: repo://scripts/run_tier1_gate.py
  - id: openwiki-source-5e56b22d4acdc248417512b2
    resource: repo://services/mcp/tool_catalog.py
  - id: openwiki-source-ba35cf09294c42833e6b72a4
    resource: repo://tests/test_alexa_smart_home_transitions.py
  - id: openwiki-source-93f1a70c2b5503b003d7fc91
    resource: repo://tests/test_camera_health.py
  - id: openwiki-source-ec91951fe94503e4488ace91
    resource: repo://tests/test_migration_cycle.py
  - id: openwiki-source-76aac06b8fdf4a0cc8a934ff
    resource: repo://tests/test_package_detection.py
  - id: openwiki-source-a5ac8b27657a56e98c7963a7
    resource: repo://tests/test_ring_event_visual_routing.py
  - id: openwiki-source-96f961ffa9272f1eff25594e
    resource: repo://tests/test_staging_inspector.py
  - id: openwiki-source-e18e678f31d0d030c1ccc6d0
    resource: repo://tests/test_tier1_gate.py
generated: { by: "codex", at: "2026-12-12T16:36:57.048Z" }
---

# Testing and Operations

Verification is split between focused Python and web tests, database-backed
integration checks, generated MCP contract checks, and service operations.
OpenSpec scenarios define expected behavior; tests tied to those requirements
identify the requirement in their docstrings.

## Local and CI checks

The root Python project uses `uv`, Ruff, Pyright, and pytest. The companion web
app defines its own lint, typecheck, build, test, and end-to-end commands under
`apps/web/`. Many Python tests require Postgres; the database test support
creates isolated databases for them. Run migration round trips only against a
disposable database.

The quality workflow runs formatting and static checks, initializes database
roles and schema, runs the non-LangSmith test suite, and evaluates the worker
SLO budget. The path-filtered build workflow selects web and Docker builds
based on touched source areas.

The Tier 1 PR gate script runs a bounded group of Python, web, MCP contract,
and database checks. It creates an isolated role configuration for test
Postgres, records duration JSON, and enforces a rolling duration ceiling: an
initial fixed ceiling applies before enough runs exist, then a p95 budget uses
recent run artifacts. The matching `tier1-pr.yml` uploads the duration record.

The migration-cycle script retargets validated admin and migrator URLs to the
dedicated `test_migrations` database, verifies its owner and connecting role,
then runs upgrade, one-step downgrade, and upgrade-to-head. The staging MCP
inspector checks `tools/list` against the checked-in contract for every
access-level, look-in, and person-at-home profile using strict schema
validation. The contract covers twelve human combinations (three access levels
times two look-in states times two resident states) plus the system-agent
profile. Its scheduled workflow runs on the private staging runner and requires
configured URL and profile tokens.

## Focused test map

- `tests/test_import_boundaries.py` guards the core/service dependency
  direction.
- `tests/test_source_hygiene.py` and `tests/test_sql_clock_lint.py` check
  repository configuration and SQL clock conventions.
- `tests/test_mcp_tool_contract.py` and
  `tests/test_mcp_tool_eval_matrix.py` cover tool schemas and role profiles.
- `tests/test_migration_cycle.py`, `tests/test_tier1_gate.py`, and
  `tests/test_staging_inspector.py` verify the corresponding gate scripts.
- `tests/test_ring_event_observability.py`,
  `tests/test_ring_event_visual_routing.py`,
  `tests/test_ring_home_activity.py`, and
  `tests/test_worker_ring_webhook_followups.py` cover Ring event preservation,
  button handling, subtype routing, exact-label counts, and retries.
- `tests/test_package_detection.py`, `tests/test_package_watch_jobs.py`,
  `tests/test_camera_health.py`, and `tests/test_event_visual_checks.py` cover
  package crop policy, shared quality evaluation, and configured visual checks.
- `tests/test_mcp_camera_tool_units.py` and `tests/test_vision_delivery.py`
  cover per-camera results, answer bounds, and prohibited visual claims.
- `tests/test_alexa_smart_home_transitions.py` and
  `tests/test_mcp_home_read.py` cover sensor history and the bounded activity
  view; database-backed cases require the configured test database.
- `tests/test_agent_mcp_tools.py`, `tests/test_agent_chat.py`, and
  `tests/test_agent_graph.py` cover activity guidance and streamed answers.
- Service and workflow-focused tests exercise Postgres state transitions,
  provider boundaries, and durable job behavior.

## Health and incident procedures

API, MCP, agent, and worker processes expose health or readiness endpoints.
Worker readiness includes supervised loop health; database-backed services
also check schema readiness. Metrics and structured logs cover durable job
delay, dead work, deliveries, camera work, and provider failures.

`docs/runbook.md` contains procedures for worker health, delayed jobs, Ring
token refresh failures, provider incidents, database recovery exercises, and
stuck agent confirmation threads. It separates local Compose WAL checks from
Neon recovery procedures and requires recovery drills to use a separate branch.

Use the specific page for the relevant system: [Runtime Architecture](../architecture/runtime.md),
[Persistence and Authorization](../architecture/persistence.md),
[Durable Jobs and Scheduling](../workflows/durable-jobs.md), or
[Ring Integration](../integrations/ring.md).
