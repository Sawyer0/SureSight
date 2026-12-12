---
type: integration
title: Alexa Integrations
description: Covers the custom Alexa skill and Smart Home relay paths, consent-gated virtual sensor discovery and reporting, and check-in reminder and trigger behavior.
tags: [alexa, integration, check-ins, virtual-sensors]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-12T16:36:57.048Z
sources:
  - id: openwiki-source-e6b3b56e5b1251e492e7de7a
    resource: repo://packages/suresight_core/alexa/reminders.py
  - id: openwiki-source-3e1854aeff5322618d913af7
    resource: repo://packages/suresight_core/alexa/smart_home_store.py
  - id: openwiki-source-1afae1904c1f7e41788ac1fc
    resource: repo://packages/suresight_core/alexa/smart_home.py
  - id: openwiki-source-093a63dfdf6a2519b8de42ae
    resource: repo://services/api/routes/alexa_smart_home.py
  - id: openwiki-source-ce4303bc15d910452d15d50f
    resource: repo://services/worker/checkin_jobs.py
  - id: openwiki-source-992b64cef0d92e4583a4fe97
    resource: repo://tests/test_alexa_smart_home_triggers.py
generated: { by: "codex", at: "2026-12-12T14:31:18.269Z" }
---

# Alexa Integrations

SureSight has two Alexa-facing paths. The custom skill handles check-in actions
and the Reminders API. The Smart Home path exposes consent-gated virtual
`Alexa.ContactSensor` endpoints and handles account grants, discovery, state
reports, and proactive ChangeReport events.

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
operational state such as camera health, low light, package waiting, or a
check-in trigger. It is not an identity or security-event feed.

Each actual state change is also appended to
`app.alexa_virtual_sensor_transitions` with its previous state, new state, and
timestamp. Repeated updates that leave the state unchanged do not create a
transition. ChangeReport jobs are debounced by ten seconds per sensor, and
updates are not queued for homes without an active Alexa Smart Home link.
Alexa-linked check-in actions resolve an accepted membership marked
`is_person_at_home`, independent of its access level; the role remains part of
the approval and audit context for voice changes.

State changes enqueue durable `alexa_change_report` jobs. The worker dispatches
the event through the Alexa Smart Home client, which refreshes LWA credentials
when needed and retries rate-limited Event Gateway requests within a bounded
retry policy. A link rejected with `invalid_grant` requires account relinking.

## Check-in skill and reminders

The custom skill routes arrive at `services/api/routes/alexa.py`. The
Reminders client creates or updates the household's daily reminder using the
Alexa API endpoint and the in-session access token. The worker's due-check-in
handler can also open the `check_in_trigger` sensor and schedules a durable
reset one minute later. This virtual-sensor path is feature- and consent-gated;
the reset restores the normal detected state.

The reminder and the Smart Home trigger are separate integrations: the
reminder prompts the person, while the virtual sensor can launch an Alexa
Routine configured by the household. Actual Echo behavior and provider timing
must be verified on the relevant integration hardware; repository tests only
establish the request, state-transition, and job contracts.

## Focused tests

- `tests/test_alexa_skill.py` exercises custom skill behavior.
- `tests/test_alexa_smart_home_routes.py` covers bridge authentication,
  directive dispatch, discovery, and state reporting.
- `tests/test_alexa_smart_home_triggers.py` verifies the check-in sensor opens,
  resets, and remains disabled when its setting is off.
- `tests/test_alexa_smart_home_worker.py` checks durable ChangeReport
  dispatch and malformed job handling.

Related flows: [Check-ins and Escalation](../workflows/check-ins.md),
[Camera and Vision Workflows](../workflows/camera-vision.md), and
[MCP Tools and Agent](mcp-agent.md).
