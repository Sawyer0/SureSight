---
type: architecture
title: Runtime Architecture
description: Maps SureSight's web companion and four Python services, their runtime responsibilities, and the shared core that owns domain rules and persistence behavior.
tags: [architecture, runtime, services, boundaries]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-11T18:50:29.981Z
sources:
  - id: openwiki-source-b79fbbd921df689b4bbdc82f
    resource: repo://docker-compose.yml
  - id: openwiki-source-115b2dad781e2a2c5b5a980d
    resource: repo://docs/architecture.md
  - id: openwiki-source-23775c3de52f3ab95a13cb8b
    resource: repo://README.md
  - id: openwiki-source-80dc280232bf8233ed0a9dbc
    resource: repo://services/agent/main.py
  - id: openwiki-source-40889fd86aa33436d200cc60
    resource: repo://services/api/main.py
  - id: openwiki-source-84034c839f0cd2913fc23ace
    resource: repo://services/mcp/main.py
  - id: openwiki-source-0bf8f3d5f0ae1b8f0631ee7b
    resource: repo://services/worker/main.py
generated: { by: "codex", at: "2026-12-11T18:50:29.981Z" }
---

# Runtime Architecture

SureSight is a monorepo with a Next.js web companion, a FastAPI ingress service,
a private FastMCP tool boundary, a LangGraph agent host, a Python worker, and a
shared `suresight_core` package. The dependency direction is inward: services
use the core for domain rules and integrations, while the core does not import
services or the web application.

## Processes and responsibilities

- **Web companion (`apps/web`)** renders account, home, settings, consent,
  confirmation, and camera views. It calls the public API.
- **API (`services/api`)** handles user and Ring ingress, web sessions,
  confirmations, Alexa routes, and REST/SSE communication with the agent.
- **MCP (`services/mcp`)** exposes the private role-filtered tool server. It
  verifies signed caller context and connects tools to the database using
  scoped roles.
- **Agent (`services/agent`)** hosts LangGraph chat and resume routes and stores
  graph checkpoints in Postgres. It calls the MCP service for deterministic
  application actions and reads.
- **Worker (`services/worker`)** claims durable jobs, reconciles schedules,
  expires pending confirmations, and runs delivery and camera-related work.
- **Core (`packages/suresight_core`)** owns reusable authorization, database,
  Ring, camera/vision, delivery, check-in, change-application, and job behavior.

The primary path for conversational actions is web or another client to the
API, then the agent, then the signed MCP boundary, then core behavior and
Postgres. The worker processes queued work independently of a request and uses
the same core contracts. Ring webhooks enter through the API; external provider
calls are routed through core integrations.

## Local runtime

`docker-compose.yml` defines Postgres, a migration service, API, MCP, agent,
worker, and a mock Ring server. The migration service applies Alembic before
the application services start. The API is published on port 8000; MCP, agent,
and worker expose internal health listeners to the Compose network. The web
application is run separately, with `docker-compose.web-e2e.yml` available for
its end-to-end environment.

Each Python service has a module entrypoint and a settings module. Service
configuration belongs in those settings modules; environment values are
validated there rather than inferred from caller arguments. Readiness checks
include database schema state where relevant. See
[Persistence and Authorization](persistence.md) for role separation and
identity checks, and [Testing and Operations](../operations/testing.md) for
health and verification procedures.

## Boundaries

The separation keeps transport concerns in their owning process and domain
rules in the shared core. `tests/test_import_boundaries.py` checks that services
do not import sibling services or the web app, and that the core does not
import either. Product safety requirements and user-visible goals are described
in `docs/concepts_brief.md`; active OpenSpec scenarios and executable behavior
remain authoritative for acceptance details.
