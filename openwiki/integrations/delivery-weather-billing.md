---
type: integration
title: Delivery, Weather, and Billing
description: Explains durable notification routing, National Weather Service alert inputs, and Ring subscription state as used by feature entitlement checks.
tags: [notifications, weather, billing, integrations]
verified:
  - by: openwiki/0.9.0
    at: 2026-12-14T00:34:45.898Z
sources:
  - id: openwiki-source-759e789a9f45747d7d126ab4
    resource: repo://packages/suresight_core/billing/coverage.py
  - id: openwiki-source-e6d9cf01aa7437f2688e132e
    resource: repo://packages/suresight_core/billing/subscriptions.py
  - id: openwiki-source-4711d53508de98354db727f8
    resource: repo://packages/suresight_core/channels/delivery_records.py
  - id: openwiki-source-fd5d9eef46ca140d0033c3f5
    resource: repo://packages/suresight_core/channels/delivery_router.py
  - id: openwiki-source-28af00e2c820827dcfcf1e1b
    resource: repo://packages/suresight_core/weather/nws_alerts.py
generated: { by: "codex", at: "2026-12-14T00:34:45.898Z" }
---

# Delivery, Weather, and Billing

These integrations feed camera results, condition alerts, and storm checks.
Provider calls are separated from domain decisions, and
results are recorded so retries can reconcile prior work.

## Notification delivery

`packages/suresight_core/channels/` contains provider adapters for email, SMS,
and web push, along with recipient preferences, routing, and delivery records.
The router orders configured recipient channels according to a fixed product
order, respects quiet hours for non-emergency notices, and applies subscription
gating to configured non-emergency text delivery. Emergency delivery follows
its own path and is not suppressed by quiet hours or the paid-text gate.

Before provider I/O, routing writes a durable `sending` delivery row with a
deduplication key for the request, recipient, kind, channel, and emergency
reference where applicable. It then records sent, failed, or pending outcomes.
An uncertain in-progress send is reconciled with provider status when
available; it is not blindly resent. API routes receive provider webhooks and
subscription registration, while workers invoke the same core delivery
contracts for queued notifications.

## Weather alerts

The weather integration uses National Weather Service point lookup and active
alerts. It validates coordinates and response fields, and filters to actual
severe or extreme alerts. Weather results can schedule a storm-check workflow;
the worker owns the durable cooldown and notification timing. A repository test
can validate parsing and filtering, but live provider availability and ZIP or
location behavior are external and should not be inferred from unit tests.

## Ring subscription entitlement

`packages/suresight_core/billing/subscriptions.py` validates Ring's
location-scoped subscription snapshot. Active paid coverage maps to `active`,
active trial coverage maps to `trialing`, and an inactive or missing location
maps to `lapsed`. Only recognized `trialing` and `active` home statuses allow
paid features. The staging override is rejected in production.

The Ring integration supplies the authoritative subscription snapshot. Camera
coverage is resolved from the union of active device-scoped and location-scoped
entitlements, then cached per camera; paid features require active or trialing
coverage. Local entitlement checks consume persisted status. See
[Ring Integration](ring.md) for account linking and provider ingress.
Representative tests include
`tests/test_channel_delivery.py`, `tests/test_weather_nws_alerts.py`,
`tests/test_ring_billing_subscriptions.py`, and
`tests/test_subscription_entitlement_gates.py`.

Related workflows: [Camera and Vision Workflows](../workflows/camera-vision.md)
and [Durable Jobs and Scheduling](../workflows/durable-jobs.md).
