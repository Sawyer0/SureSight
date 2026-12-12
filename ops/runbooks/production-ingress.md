# Production ingress deployment

`infra/production-ingress.yml` creates an internet-facing HTTPS ALB, web and API
IP target groups, path routing to the API, and an associated regional WAF web
ACL. Deploy it in the same AWS region as the ACM certificate and target IPs.

## Inputs

Supply the VPC ID, at least two public subnet IDs in distinct Availability
Zones, the regional ACM certificate ARN, and private IPv4 addresses and ports
for both the web and API targets. The targets must be reachable from the ALB
security group on their configured ports. Set `WebHealthCheckPath` and
`ApiHealthCheckPath` to endpoints that return a successful HTTP status without
interactive authentication. The defaults are `/healthz` and `/readyz`.

`ApiPathPatterns` defaults to `/api/*`, `/webhooks/ring`, `/alexa`, and
`/alexa/smart-home`. Add any other API endpoint patterns used by this
deployment. Those callback paths route to the API target group and are the
only paths excluded from the WAF rate rule, and only for POST requests.
`RateLimitRequests` sets the per-source-IP request threshold in each WAF
five-minute evaluation window. `AllowedIngressCidr` defaults to all IPv4
clients; provide a narrower CIDR when the deployment has a known client range.

## Staged rollout

Deploy with `RateRuleAction=COUNT`. Confirm both target groups report healthy,
HTTPS serves the expected certificate, API path routing reaches the API, and
the WAF metrics `<stack-name>-ingress` (`AllowedRequests`) and
`<stack-name>-rate-limit` (`CountedRequests` during observation) are visible in
CloudWatch under `AWS/WAFV2`. Exercise ordinary paths above and below the
configured threshold from representative client addresses. Review sampled WAF
requests and rate metrics for legitimate traffic before switching to
`RateRuleAction=BLOCK`; in block mode, the rule reports `BlockedRequests`.

Change the action with a CloudFormation stack update after the observation
window. Continue watching the WAF metric, ALB target health, and application
5xx rate after enabling blocks.

## Callback checks

Send valid and invalid signed requests to `POST /webhooks/ring`, `POST /alexa`,
and `POST /alexa/smart-home` through the ALB. Confirm they reach the API and
that valid requests pass the application's Ring signature verification,
Alexa request signature and skill checks, or smart-home bridge signature
check. Invalid authentication must still be rejected by the application.
Check GET requests to these paths and POST requests to adjacent paths as
ordinary rate-rule traffic. The WAF exception does not grant application
access or bypass callback authentication.

## Rollback

If blocking affects legitimate requests, update the stack to
`RateRuleAction=COUNT` immediately and confirm the WAF block responses stop.
Keep collecting the rate metric and sampled requests while adjusting the
threshold or investigating traffic. If routing, TLS, or target health regresses,
restore the previously deployed CloudFormation template and parameter values,
then verify the previous listener, certificate, target health, and callback
behavior before closing the rollback.
