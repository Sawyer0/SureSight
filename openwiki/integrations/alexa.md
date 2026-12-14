---
type: integration
title: Alexa Integrations
description: Covers the custom Alexa skill and Smart Home relay paths, consent-gated virtual sensor discovery and reporting, and check-in reminder and trigger behavior.
tags: [alexa, integration, check-ins, virtual-sensors]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-14T00:34:45.898Z
sources:
  - id: openwiki-source-e6b3b56e5b1251e492e7de7a
    resource: repo://packages/suresight_core/alexa/reminders.py
  - id: openwiki-source-3e1854aeff5322618d913af7
    resource: repo://packages/suresight_core/alexa/smart_home_store.py
  - id: openwiki-source-1afae1904c1f7e41788ac1fc
    resource: repo://packages/suresight_core/alexa/smart_home.py
  - id: openwiki-source-8d3d916d62b63e73923f7127
    resource: repo://services/api/alexa_intents.py
  - id: openwiki-source-49b81821251fd8a1fb9899d5
    resource: repo://services/api/alexa_persistence.py
  - id: openwiki-source-093a63dfdf6a2519b8de42ae
    resource: repo://services/api/routes/alexa_smart_home.py
generated: { by: "codex", at: "2026-12-14T00:34:45.898Z" }
---

# Alexa Integrations

SureSight's V1 Alexa skill answers deterministic current-state questions about
camera health and Package Waiting. The separate Smart Home integration exposes
consent-gated virtual `Alexa.ContactSensor` endpoints and handles account
grants, discovery, state reports, and proactive ChangeReport events.

## Smart Home relay and sensor state

`services/api/routes/alexa_smart_home.py` accepts the Smart Home directive
through `/alexa/smart-home`. It limits request size, verifies the configured
bridge signature, validates the skill ID, and dispatches supported
`AcceptGrant`, `Discover`, and `ReportState` directives. Login with Amazon
tokens are stored through the core store using its token keyring. Endpoint URLs
are restricted to approved Alexa regional HTTPS hosts.

Discovery and state reporting require active virtual-sensor consent. The core
store creates and reads per-home sensor records; camera and package workflows
update those records when their state changes. The sensor represents an
operational state such as camera health, low light, or package waiting. It is
not an identity or security-event feed.

Each actual state change is also appended to
`app.alexa_virtual_sensor_transitions` with its previous state, new state, and
timestamp. Repeated updates that leave the state unchanged do not create a
transition. ChangeReport jobs are debounced by ten seconds per sensor, and
updates are not queued for homes without an active Alexa Smart Home link.
Current-state voice answers come from a bounded database query. Attention
answers include confirmed offline, view-blocked or changed, and needs-light
states; package answers reflect the current Package Waiting state. Unconfirmed
checks are not reported as camera faults.

State changes enqueue durable `alexa_change_report` jobs. The worker dispatches
the event through the Alexa Smart Home client, which refreshes LWA credentials
when needed and retries rate-limited Event Gateway requests within a bounded
retry policy. A link rejected with `invalid_grant` requires account relinking.

## Alexa voice skill

The custom skill routes arrive at `services/api/routes/alexa.py` and dispatch
the all-cameras-watching, camera-needs-attention, and package-waiting questions
through `services/api/alexa_persistence.py`. Responses name the affected camera
or report that no attention is needed. Alexa routine behavior and provider
timing must be verified on the relevant hardware; repository tests establish
the request and answer contracts only.

## Focused tests

- `tests/test_alexa_current_state.py` covers current-state answers and filtering.
- `tests/test_alexa_smart_home_routes.py` covers bridge authentication,
  directive dispatch, discovery, and state reporting.
- `tests/test_alexa_smart_home_triggers.py` verifies virtual sensor transitions.
- `tests/test_alexa_smart_home_worker.py` checks durable ChangeReport
  dispatch and malformed job handling.

Related flows: [Camera and Vision Workflows](../workflows/camera-vision.md) and
[MCP Tools and Agent](mcp-agent.md).
