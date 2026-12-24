# Production deployment on EC2

The production web app and landing page run on Vercel. The API runs on one
Ubuntu EC2 instance with Docker Compose and Caddy; Neon remains the database.
`docker-compose.prod.yml` publishes only Caddy on TCP 80 and 443. Caddy sends
all HTTPS requests, including `POST /ring/token-exchange` and
`POST /webhooks/ring`, to the API container. MCP, agent, and worker have no
host-published ports.

## Instance and network

Reuse stopped `suresight-test` (`i-093d1e1735d343ee1`, `m7i-flex.large`,
`us-east-1c`) for the first deployment. It has 2 vCPUs and 8 GiB RAM, a
reasonable starting point for four service containers plus Caddy. It is an
Intel x86_64 instance, so build and run the repository's amd64 image; arm64 is
not required. Review its attached disk size and contents before reuse. Do not
put secrets or customer data on an instance whose contents have not been
reviewed.

At the public On-Demand Linux rate of about $0.09576/hour, the instance is
about $69.90/month at 730 hours. One public IPv4 address adds about $3.65/month;
a 30 GiB gp3 disk adds about $2.40/month. Baseline estimate: **about $76/month**,
before data transfer, snapshots, taxes, or existing disk charges. Pricing
references: [EC2 M7i pricing](https://comparecloudservices.com/providers/aws/services/amazon-ec2/pricing/m7i-flex-large),
[public IPv4 pricing](https://aws.amazon.com/vpc/pricing/), and
[EBS pricing](https://aws.amazon.com/ebs/pricing/).

Attach a security group with inbound TCP 80 and 443 from `0.0.0.0/0` and
`::/0` only. Do not open SSH. Use Systems Manager Session Manager or EC2
Instance Connect Endpoint for administration. Give the instance an Elastic IP
and have J'Lynn add the Name.com A record `api.suresight.app` pointing to that
address. Do not expose port 8000, 8001, 8002, or 8003.

Attach an instance profile with SSM Parameter Store read access to
`/suresight/production/*` and KMS decrypt access for those SecureStrings. Add
only the AWS permissions the selected features require: Bedrock model access
for agent/vision, and S3 access for media. Keep deployment credentials out of
the instance environment and shell history.

## Production environment

Store each value as an SSM SecureString below `/suresight/production/` using
the environment variable name as the final path component. The loader rejects
missing required values and unknown names, does not print values, and writes
the generated `.env` with mode 0600. The Ring developer access token from
`.env.example` is development-only and must not be added.

Required values from `.env.example`:

| Variable | Purpose |
| --- | --- |
| `SURESIGHT_API_APP_ORIGIN` | Must be `https://app.suresight.app`. |
| `SURESIGHT_AGENT_INTERNAL_TOKEN` | Authenticates API-to-agent calls. |
| `SURESIGHT_MCP_SESSION_SIGNING_KEY` | Signs MCP sessions. |
| `SURESIGHT_LIVE_VIEW_SIGNING_KEY` | Signs live-view access. |
| `SURESIGHT_RING_APPSTORE_HMAC_KEY` | Verifies Ring Appstore requests. |
| `SURESIGHT_RING_WEBHOOK_SIGNING_KEY` | Verifies Ring webhook requests. |
| `SURESIGHT_RING_OAUTH_CLIENT_ID` | Ring OAuth client ID. |
| `SURESIGHT_RING_OAUTH_CLIENT_SECRET` | Ring OAuth client secret. |
| `SURESIGHT_RING_APP_NAME` | Registered Ring app name. |
| `SURESIGHT_RING_APP_VERSION` | Registered Ring app version. |
| `SURESIGHT_RING_HARDWARE_ID` | Registered Ring hardware ID. |
| `SURESIGHT_RING_TOKEN_ENCRYPTION_KEYS` | Versioned token encryption key JSON. |
| `SURESIGHT_RING_CURRENT_KEY_VERSION` | Active token encryption key version. |
| `SURESIGHT_RING_STATIC_EGRESS_PROXY_URL` | Optional Ring static egress proxy URL. |
| `SURESIGHT_ALEXA_SMART_HOME_SKILL_ID` | Optional Alexa skill ID. |
| `SURESIGHT_ALEXA_SMART_HOME_BRIDGE_SECRET` | Optional Alexa bridge secret. |
| `SURESIGHT_ALEXA_LWA_CLIENT_ID` | Optional Alexa LWA client ID. |
| `SURESIGHT_ALEXA_LWA_CLIENT_SECRET` | Optional Alexa LWA client secret. |
| `SURESIGHT_ALEXA_TOKEN_KEYS` | Optional Alexa token keys. |
| `SURESIGHT_ALEXA_EVENT_GATEWAY_URL` | Optional approved Alexa gateway URL. |
| `SURESIGHT_WEATHER_USER_AGENT` | Weather.gov product and contact identity. |
| `SURESIGHT_TEXT_ENABLED` | Explicit production text feature setting. |
| `SURESIGHT_WORKER_ADMIN_OPERATOR_TOKEN` | Protects worker operator routes. |
| `SURESIGHT_OTLP_ENDPOINT` | OTLP base endpoint. |
| `SURESIGHT_OTLP_HEADERS` | OTLP authorization header. |

Additional production values required by the services or Compose:

- `AWS_REGION`, `SURESIGHT_APP_ALEMBIC_HEAD`, and `SURESIGHT_MEDIA_S3_BUCKET`.
- Neon URLs: `DATABASE_URL_DIRECT` (migration role),
  `SURESIGHT_API_DATABASE_URL`, `SURESIGHT_API_ACCOUNT_PURGE_DATABASE_URL`,
  `SURESIGHT_API_LANGGRAPH_DATABASE_URL`, `SURESIGHT_MCP_DATABASE_URL`,
  `SURESIGHT_MCP_WRITE_DATABASE_URL`, `SURESIGHT_AGENT_DATABASE_URL`,
  `SURESIGHT_AGENT_DATABASE_URL_DIRECT`, and `SURESIGHT_WORKER_DATABASE_URL`.
- `SURESIGHT_API_WEB_SESSION_SIGNING_KEY` and
  `SURESIGHT_AGENT_BEDROCK_MODEL_ID`.
- Email and push delivery: `SURESIGHT_EMAIL_PROVIDER=resend`,
  `SURESIGHT_RESEND_API_KEY`, `SURESIGHT_RESEND_FROM`,
  `SURESIGHT_RESEND_WEBHOOK_SECRET`, `SURESIGHT_VAPID_PUBLIC_KEY`,
  `SURESIGHT_VAPID_PRIVATE_KEY_PEM`, and `SURESIGHT_VAPID_SUBJECT`.
- Explicit vision choices: `SURESIGHT_VISION_BEDROCK_ENABLED`,
  `SURESIGHT_VISION_LIVE_TRANSPORT_VERIFIED`; optionally set
  `SURESIGHT_VISION_BEDROCK_MODEL_ID` and `SURESIGHT_VISION_STREAM_PROTOCOL`.
- Optional `SURESIGHT_AGENT_BEDROCK_FALLBACK_MODEL_ID`.

The SSM loader's allowlist is the authoritative list of accepted names. Review
it when adding or removing application settings.

## First deployment

After the PR is merged and the instance is approved and prepared:

1. Install Docker Engine and the Compose plugin on Ubuntu 24.04. Check out the
   approved commit under an operator-owned directory.
2. In a Session Manager shell, fetch parameters without displaying them:

   ```sh
   sudo install -d -m 0750 /etc/suresight
   sudo python3 scripts/load_prod_env_from_ssm.py \
     --path /suresight/production \
     --region us-east-1 \
     --output /etc/suresight/.env
   sudo chown root:root /etc/suresight/.env
   sudo chmod 0600 /etc/suresight/.env
   ```

3. From the checkout, use the generated file and make sure the current
   migration head is set in SSM. Run the migration once, then start services:

   ```sh
   sudo docker compose --env-file /etc/suresight/.env -f docker-compose.prod.yml \
     --profile ops run --rm migrate
   sudo docker compose --env-file /etc/suresight/.env -f docker-compose.prod.yml up -d --build
   ```

4. Confirm `api`, `mcp`, `agent`, and `worker` report healthy; check
   `https://api.suresight.app/healthz` and `/readyz`. Exercise valid and invalid
   signed `POST /ring/token-exchange` and `POST /webhooks/ring` calls and verify
   application authentication rejects invalid signatures.
5. Set the Vercel production variable
   `NEXT_PUBLIC_SURESIGHT_API_URL=https://api.suresight.app`, deploy the app at
   `app.suresight.app`, and verify the web app uses the API. Keep the landing
   page at `suresight.app`.

## Update and rollback

For each approved update, fetch the new SSM values, check out the intended
commit, and rebuild the image. Run the one-off migration before restarting
services when the release includes a schema change. Then run
`sudo docker compose --env-file /etc/suresight/.env -f docker-compose.prod.yml up
-d --build` and verify both public health endpoints and signed callbacks.

To roll back an application release, check out the previous known-good commit,
regenerate `.env` if that release needs different parameter names, rebuild,
and restart using the same sudo Compose command. Apply a database downgrade only
when the migration explicitly supports it and the rollback plan has been
reviewed; otherwise restore a compatible database backup before starting the
old application. Never downgrade by guesswork.

## Logs and operations

Use `sudo docker compose --env-file /etc/suresight/.env -f docker-compose.prod.yml
ps` to inspect health. Follow service logs with
`sudo docker compose --env-file /etc/suresight/.env -f docker-compose.prod.yml logs
--tail=200 -f api worker agent mcp caddy`. Check Caddy logs for certificate or
upstream errors, and API/worker logs by request ID for callback persistence,
email, and job failures. Do not print `.env` or include secret values in
support reports.

V1 has one verified account holder for each home. The holder can request
deletion from the web app after typing `DELETE MY DATA`; the API derives the
holder from the verified session. Deletion removes SureSight home records,
agent checkpoints, and stored media, revokes web sessions, attempts Ring
unlinking, and sends a confirmation email. It does not delete the holder's
Ring account. If a purge is incomplete, investigate by request ID and home ID;
do not mark it complete while records remain.

The API uses direct Postgres connections. Before increasing API replicas or
traffic, record Neon connection limits and reserve capacity for worker, MCP,
migrations, and operator access. Watch Neon active connections alongside API
latency and 5xx rates. Recalculate the service connection budget before
changing connection limits.

## Approval before anything goes live

Review and merge this PR, then separately approve the EC2 reuse/start and disk
review, security group and Elastic IP changes, instance profile permissions,
SSM SecureString population, Neon migration, DNS A record, and Vercel
production environment/deployment. No AWS resource has been started, changed,
or deleted as part of preparing this configuration.
