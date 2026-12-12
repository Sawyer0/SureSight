---
type: navigation
title: Repository Quickstart
description: Routes developers and maintainers to SureSight's architecture, safety-sensitive workflows, integrations, testing gates, and operational guidance.
tags: [navigation, quickstart, repository]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-12T15:04:47.104Z
sources:
  - id: openwiki-source-8037e2358a2c4f9b2c722a11
    resource: repo://AGENTS.md
  - id: openwiki-source-a34feae52fb71dbfc7dbc1de
    resource: repo://packages/suresight_core/changes/confirmation_policy.py
  - id: openwiki-source-05ccef8d4cf1698187f20464
    resource: repo://pyproject.toml
  - id: openwiki-source-23775c3de52f3ab95a13cb8b
    resource: repo://README.md
  - id: openwiki-source-55b55d389579e40a5e147029
    resource: repo://services/mcp/change_tool.py
generated: { by: "codex", at: "2026-12-12T14:31:18.269Z" }
---

# Repository Quickstart

Use this map to find the implementation and tests behind a SureSight system.
The shared core contains domain rules and provider adapters; the API, MCP,
agent, worker, and web companion own their runtime boundaries. OpenSpec
scenarios define behavioral acceptance, and the current implementation and
focused tests show what is implemented.

## Start by task

- **Understand the processes and request flow:** [Runtime Architecture](architecture/runtime.md)
- **Trace database roles, identity, or authorization:** [Persistence and Authorization](architecture/persistence.md)
- **Understand a proposed setting or membership change:** [Change Requests and Approval](workflows/change-approval.md). Ordinary caller-controlled settings use the requester's verified consent; access grants and media-sharing changes require a different eligible approver. The broad self-approval sentence in `AGENTS.md` has not yet been aligned with those action-specific rules.
- **Follow a daily check-in or escalation:** [Check-ins and Escalation](workflows/check-ins.md)
- **Trace a camera question, live view, or scheduled watch:** [Camera and Vision Workflows](workflows/camera-vision.md)
- **Understand queue leases, retries, or worker health:** [Durable Jobs and Scheduling](workflows/durable-jobs.md)
- **Understand who SureSight serves and its user-facing features:** [People and Features](product/people-and-features.md)
- **Find the browser UI and its API calls:** [Web Companion](product/web-companion.md)
- **Explore Ring linking and webhooks:** [Ring Integration](integrations/ring.md)
- **Explore Alexa triggers and reminders:** [Alexa Integrations](integrations/alexa.md)
- **Explore MCP tools and agent conversations:** [MCP Tools and Agent](integrations/mcp-agent.md)
- **Explore notifications, weather, or subscription entitlements:** [Delivery, Weather, and Billing](integrations/delivery-weather-billing.md)
- **Find tests, CI gates, health checks, or incident procedures:** [Testing and Operations](operations/testing.md)

## Repository entrypoints

`README.md` documents the project overview and local development commands.
`docs/concepts_brief.md` records product intent and safety bounds;
`docs/architecture.md` maps current component ownership; and `docs/runbook.md`
contains operator procedures. The active OpenSpec changes and scenarios are
the behavioral requirements. Do not infer external Ring, Alexa, or weather
provider behavior from mocks or local tests alone.

The Python project uses `uv` and requires Python 3.12 or later. The web
companion has its own command set under `apps/web/`. See
[Testing and Operations](operations/testing.md) before running database-backed
or migration checks.
