# Production deployment on EC2

The production web app and landing page run on Vercel. The API runs on one
Ubuntu EC2 instance with Docker Compose and Caddy; Neon remains the database.
`docker-compose.prod.yml` publishes only Caddy on TCP 80 and 443. Caddy sends
all HTTPS requests, including `POST /ring/token-exchange` and
`POST /webhooks/ring`, to the API container. MCP, agent, and worker have no
host-published ports.

## Instance and network

Reuse stopped `suresight-test` (`i-093d1e1735d343ee1`, `us-east-1c`) and change
its instance type to **t3.small while it is stopped**, after reviewing the
attached disk size, contents, and backup needs. Do not launch a replacement
instance. T3.small has 2 vCPUs and 2 GiB RAM and is x86_64, so the backend image
must remain `linux/amd64`; no arm64 build is needed.

AWS currently lists t3.small as Free Tier eligible. That does not make every
resource free: eligibility is subject to the account's remaining Free plan
credits and six-month limit, and this runbook cannot inspect the account's
current plan state. Check the Billing Free Tier page before changing the
instance. [AWS EC2 Free Tier eligibility](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/ec2-free-tier-usage.html)
lists t3.small among the eligible types.

At AWS's Linux us-east-1 On-Demand rate of about $0.0209/hour, t3.small is
about **$15.26/month** at 730 hours. One public IPv4 address adds about
$3.65/month; an example 30 GiB gp3 disk adds about $2.40/month. Baseline total:
**about $21/month**, before data transfer, snapshots, taxes, or charges for
the instance's existing disk. [AWS T3 pricing and specifications](https://aws.amazon.com/ec2/instance-types/t3/),
[public IPv4 pricing](https://aws.amazon.com/vpc/pricing/), and
[EBS pricing](https://aws.amazon.com/ebs/pricing/).

The Compose memory caps total 1,632 MiB across all seven services (including
the one-off bootstrap and migration), leaving about 416 MiB of the 2 GiB for
Ubuntu, Docker, and the SSM agent. A 2 GiB swap file adds emergency headroom;
it does not replace RAM. Use one API Uvicorn worker. This is a constrained
starting size and needs the monitoring and scale-up triggers below.

Attach a security group with inbound TCP 80 and 443 from `0.0.0.0/0` and
`::/0` only. Do not open SSH. Use Systems Manager Session Manager for
administration. Give the instance an Elastic IP
and have J'Lynn add the Name.com A record `api.suresight.app` pointing to that
address. Do not expose port 8000, 8001, 8002, or 8003.

Attach an instance profile with SSM Parameter Store read access to
`/suresight/production/*` and `/suresight/registry/*`, plus KMS decrypt access
for SecureStrings. Add only the AWS permissions the selected features require:
Bedrock model access for agent/vision, and S3 access for media. Keep registry
credentials out of the instance environment and shell history.

The GitHub Actions workflow builds and pushes a `linux/amd64` image to GHCR on
every push to `main`. It tags each image with the full commit SHA as
`sha-<commit>`. Keep the package private and use a read-only GHCR package token
for instance pulls. Store that token as SecureString
`/suresight/registry/GHCR_READ_TOKEN` and its machine-account username as String
`/suresight/registry/GHCR_USERNAME`. The token needs only `read:packages`.

## Production environment

Store secret values as SSM SecureStrings below `/suresight/production/` using
the environment variable name as the final path component. Store the
nonsecret `SURESIGHT_IMAGE_TAG` there as an SSM String. The loader rejects
missing required values and unknown names, does not print values, and writes
the application `.env` and separate `image-tag.env` with mode 0600. The optional
`AWS_BEARER_TOKEN_BEDROCK` parameter is also written only to the private
application `.env`. The Ring developer access token from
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
- `SURESIGHT_IMAGE_TAG`, set to the immutable `sha-<full-main-commit>` tag for
  the release. Update this SSM String parameter for each deployment; the loader
  writes it to `image-tag.env` separately from application settings.
- Neon URLs: `DATABASE_URL_DIRECT` (migration role),
  `SURESIGHT_API_DATABASE_URL`, `SURESIGHT_API_ACCOUNT_PURGE_DATABASE_URL`,
  `SURESIGHT_API_LANGGRAPH_DATABASE_URL`, `SURESIGHT_MCP_DATABASE_URL`,
  `SURESIGHT_MCP_WRITE_DATABASE_URL`, `SURESIGHT_AGENT_DATABASE_URL`,
  `SURESIGHT_AGENT_DATABASE_URL_DIRECT`, and `SURESIGHT_WORKER_DATABASE_URL`.
  `DATABASE_URL_DIRECT` must connect as `suresight_migrator`, and
  `SURESIGHT_AGENT_DATABASE_URL_DIRECT` must connect as `langgraph_rw`.
  Runtime URLs must set their schema in PostgreSQL connection options: append
  `options=-csearch_path%3Dapp` to the query for `SURESIGHT_API_DATABASE_URL`,
  `SURESIGHT_API_ACCOUNT_PURGE_DATABASE_URL`, `SURESIGHT_MCP_DATABASE_URL`,
  `SURESIGHT_MCP_WRITE_DATABASE_URL`, and `SURESIGHT_WORKER_DATABASE_URL`;
  append `options=-csearch_path%3Dlanggraph` for
  `SURESIGHT_API_LANGGRAPH_DATABASE_URL` and `SURESIGHT_AGENT_DATABASE_URL`.
  Preserve any existing query parameters by adding these with `&`.
  The bootstrap creates `app` as `suresight_migrator` and `langgraph` as
  `langgraph_rw`; if either schema already exists under another owner, it stops
  and requires an administrator to review and correct ownership before deploy.
  Revision `001_stage1_core` skips its `CREATE SCHEMA app` statement, so this
  bootstrap must precede Alembic. Production does not run
  `packages/suresight_core/db/bootstrap_roles.sql`; that local initialization
  file creates roles and changes settings the Neon runtime roles cannot manage.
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
2. Review the existing disk first. After approval, stop the instance and
   change `suresight-test` to `t3.small`, then start it. Do not replace or
   reformat the reviewed disk.
3. Create and enable a 2 GiB swap file. Run this once; if `/swapfile` already
   exists, or the disk does not have 2 GiB free, stop and inspect before
   changing it:

   ```sh
   sudo fallocate -l 2G /swapfile
   sudo chmod 0600 /swapfile
   sudo mkswap /swapfile
   sudo swapon /swapfile
   grep -Fxq '/swapfile none swap sw 0 0' /etc/fstab || \
     echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
   ```

4. Fetch parameters without displaying values:

   ```sh
   sudo install -d -m 0750 /etc/suresight
   sudo python3 scripts/load_prod_env_from_ssm.py \
     --path /suresight/production \
     --region us-east-1 \
     --output /etc/suresight/.env \
     --image-tag-output /etc/suresight/image-tag.env
   sudo chown root:root /etc/suresight/.env /etc/suresight/image-tag.env
   sudo chmod 0600 /etc/suresight/.env /etc/suresight/image-tag.env
   ```

5. From the checkout, make sure `SURESIGHT_IMAGE_TAG` is the SHA tag produced
   by the successful main-branch image workflow and the current migration head
   is set in SSM. Log in and pull using a temporary Docker config directory,
   then bootstrap database permissions, run migrations, and start services:

   ```sh
   auth_dir="$(sudo mktemp -d /run/suresight-docker-auth.XXXXXX)"
   trap 'sudo rm -rf "$auth_dir"' EXIT
   aws ssm get-parameter --name /suresight/registry/GHCR_READ_TOKEN \
     --with-decryption --query Parameter.Value --output text --region us-east-1 |
     sudo env DOCKER_CONFIG="$auth_dir" docker login ghcr.io \
       --username "$(aws ssm get-parameter \
         --name /suresight/registry/GHCR_USERNAME \
         --query Parameter.Value --output text --region us-east-1)" \
       --password-stdin
   sudo env DOCKER_CONFIG="$auth_dir" docker compose \
     --env-file /etc/suresight/.env \
     --env-file /etc/suresight/image-tag.env \
     -f docker-compose.prod.yml pull
   sudo rm -rf "$auth_dir"
   trap - EXIT
   sudo docker compose \
     --env-file /etc/suresight/.env \
     --env-file /etc/suresight/image-tag.env \
     -f docker-compose.prod.yml \
     --profile ops run --rm --pull never db-bootstrap
   sudo docker compose \
     --env-file /etc/suresight/.env \
     --env-file /etc/suresight/image-tag.env \
     -f docker-compose.prod.yml \
     --profile ops run --rm --pull never migrate
   sudo docker compose \
     --env-file /etc/suresight/.env \
     --env-file /etc/suresight/image-tag.env \
     -f docker-compose.prod.yml \
     up -d --no-build --pull never
   ```

6. Confirm `api`, `mcp`, `agent`, and `worker` report healthy; check
   `https://api.suresight.app/healthz` and `/readyz`. Exercise valid and invalid
   signed `POST /ring/token-exchange` and `POST /webhooks/ring` calls and verify
   application authentication rejects invalid signatures.
7. Set the Vercel production variable
   `NEXT_PUBLIC_SURESIGHT_API_URL=https://api.suresight.app`, deploy the app at
   `app.suresight.app`, and verify the web app uses the API. Keep the landing
   page at `suresight.app`.

## Update and rollback

For each approved update, merge code to `main` and wait for the image workflow
to publish `sha-<full-main-commit>`. Update the SSM String
`SURESIGHT_IMAGE_TAG`, rerun the loader to refresh `image-tag.env`, and repeat
the temporary GHCR login and pull sequence from the first-deploy step. Run the idempotent database bootstrap
before the one-off migration on every deploy. Start the
pinned image and verify both public health endpoints and signed callbacks:

```sh
sudo docker compose \
  --env-file /etc/suresight/.env \
  --env-file /etc/suresight/image-tag.env \
  -f docker-compose.prod.yml pull
sudo docker compose \
  --env-file /etc/suresight/.env \
  --env-file /etc/suresight/image-tag.env \
  -f docker-compose.prod.yml \
  --profile ops run --rm --pull never db-bootstrap
sudo docker compose \
  --env-file /etc/suresight/.env \
  --env-file /etc/suresight/image-tag.env \
  -f docker-compose.prod.yml \
  --profile ops run --rm --pull never migrate
sudo docker compose \
  --env-file /etc/suresight/.env \
  --env-file /etc/suresight/image-tag.env \
  -f docker-compose.prod.yml \
  up -d --no-build --pull never
```

To roll back an application release, set `SURESIGHT_IMAGE_TAG` to the previous
known-good `sha-<commit>` tag, rerun the loader to refresh `image-tag.env`, and
repeat the temporary registry login and pull steps. Restart using the same sudo
Compose command. Apply a
database downgrade only
when the migration explicitly supports it and the rollback plan has been
reviewed; otherwise restore a compatible database backup before starting the
old application. Never downgrade by guesswork.

## Resource monitoring and scale-up

Watch EC2 `CPUCreditBalance` and `CPUSurplusCreditsCharged`; t3.small earns
24 CPU credits per hour with a 20% baseline per vCPU. A balance that repeatedly
approaches zero or sustained surplus-credit charges means CPU demand exceeds
the low-cost baseline. Also watch `docker stats`, host available memory, swap
use, and container restarts/OOM events. Step up to at least t3.medium (4 GiB)
if a service repeatedly hits its memory cap, the host remains under memory
pressure or swaps during normal traffic, or CPU credit exhaustion coincides
with sustained latency. [AWS T3 specifications and credit rates](https://aws.amazon.com/ec2/instance-types/t3/).

## Logs and operations

Use the following command to inspect health:

```sh
sudo docker compose \
  --env-file /etc/suresight/.env \
  --env-file /etc/suresight/image-tag.env \
  -f docker-compose.prod.yml ps
```

Follow service logs with:

```sh
sudo docker compose \
  --env-file /etc/suresight/.env \
  --env-file /etc/suresight/image-tag.env \
  -f docker-compose.prod.yml logs --tail=200 -f api worker agent mcp caddy
```

Check Caddy logs for certificate or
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
review, changing the stopped instance to t3.small, security group and Elastic IP
changes, instance profile permissions, private GHCR package and read-only pull
token, SSM SecureString population, Neon migration, DNS A record, and Vercel
production environment/deployment. No AWS resource has been started, changed,
or deleted as part of preparing this configuration.
