---
type: workflow
title: Check-ins and Escalation
description: Explains consented daily check-in scheduling, resident answer actions, one-time snoozing, missed-check-in timeouts, and ranked circle escalation.
tags: [check-ins, consent, escalation, notifications]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-12T16:36:57.048Z
sources:
  - id: openwiki-source-3c833cdd6af7b8d14cdb5294
    resource: repo://docs/concepts_brief.md
  - id: openwiki-source-bd0f3a6c8fb50b268e15bfff
    resource: repo://packages/suresight_core/checkins/actions.py
  - id: openwiki-source-23e1e58b856a60827be7285c
    resource: repo://packages/suresight_core/emergencies/actions.py
  - id: openwiki-source-ce4303bc15d910452d15d50f
    resource: repo://services/worker/checkin_jobs.py
  - id: openwiki-source-b2595f4878f34afbf6768aff
    resource: repo://services/worker/checkin_schedules.py
  - id: openwiki-source-b93d10886492499327b910e0
    resource: repo://services/worker/emergency_jobs.py
  - id: openwiki-source-d8bab25d172dfdff1698c2e8
    resource: repo://tests/test_checkin_actions.py
generated: { by: "codex", at: "2026-12-12T14:31:18.269Z" }
---

# Check-ins and Escalation

Check-ins are persisted in `app.check_ins` and driven by durable worker jobs.
The person at home must have active check-in consent, and check-ins must be
enabled for the home. The worker materializes daily check-ins for configured
weekdays and local time, then enqueues a `check_in_due` job. A unique
home/kind/scheduled-time constraint prevents duplicate schedule rows.

## Prompt and resident response

The due handler rechecks consent and home settings before preparing delivery.
Depending on configuration, the prompt can use Alexa, text, or push delivery;
the Alexa ContactSensor trigger is a separate optional path. It schedules a
sensor reset after opening the check-in trigger. When a check-in is prompted,
the worker also schedules its missed-response timeout using the home's
configured wait interval.

Only the accepted member marked `is_person_at_home` can answer through an
app, SMS, or Alexa channel; the member's access level remains holder, manager,
or circle member. The answer is serialized against the check-in row. An
`okay` response confirms it; `help` opens a help emergency; `away` records an
away response. The `later` answer may be used once, moves the prompt 30 minutes
later, and reschedules the missed-response timeout. It does not count as
confirmation.

## Escalation

If the response window expires without an answer, the system agent marks the
check-in missed and opens an emergency. The worker sends emergency waves to
accepted circle members in configured escalation-rank order. The first wave
is queued with the emergency record; subsequent waves are scheduled after the
configured response window. Any accepted home member (holder, manager, or
circle member), including the person at home, can claim or close an emergency.
SureSight does not dispatch emergency services automatically.

## Tests and related behavior

`tests/test_checkin_actions.py` verifies consent, role and channel checks,
one-time snoozing, and missed-check-in escalation behavior. Worker tests cover
prompt delivery, timeout jobs, and ranked emergency waves. See [Alexa
Integrations](../integrations/alexa.md) for reminders and virtual triggers,
[Delivery, Weather, and Billing](../integrations/delivery-weather-billing.md)
for channel routing, and [Durable Jobs and Scheduling](durable-jobs.md) for
leases, retries, and schedule reconciliation.
