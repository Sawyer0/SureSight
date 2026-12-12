# Traffic and account rate limits

## Enforced limits

Postgres applies the account and camera allowances atomically. A request at a
cap is rejected and does not increment that window again.

| Operation | Allowance | Scope and window | Rejection |
| --- | ---: | --- | --- |
| Extra check-ins | 3 | Member, home-local calendar day | `RATE_LIMITED` |
| Invitation links | 2 | Member, home-local calendar day | `RATE_LIMITED` |
| Interactive camera checks | 3 | Member, UTC hour | `RATE_LIMITED` |
| Automated battery-camera looks | 12 | Camera, home-local calendar day | Watch is skipped and recorded as checked |

Day boundaries use the home's configured IANA timezone, including daylight
saving changes. Interactive camera checks use UTC hour boundaries. Limits are
database decisions; application replicas share the same atomic counters.

## Metrics and escalation

The application exports
`suresight_postgres_rate_limit_decisions_total` with only the fixed `operation`
and `decision` values. Use the `rejected` series to identify which cap is
being reached. These series contain no IP, home, member, account, or device
labels.

The AWS WAF WebACL publishes its standard `AllowedRequests` metric. The
rate-limit rule publishes `CountedRequests` during COUNT rollout and
`BlockedRequests` during BLOCK rollout under metric name
`${AWS::StackName}-rate-limit` in the `AWS/WAFV2` namespace. These CloudWatch
metrics use only Region, WebACL, and Rule dimensions. Review them in aggregate
with the application rejection series. WAF metrics are produced outside the
application process and therefore do not appear in its OpenTelemetry export.

For a WAF spike, follow the ingress incident runbook and inspect aggregate
CloudWatch traffic before changing a rule. For a sustained rise in Postgres
rejections, check service health and the corresponding operation's demand;
escalate unexplained sustained increases to the on-call engineer. Do not raise
a cap to clear an alert. A cap change requires product and safety
review because it changes user-visible account behavior.
