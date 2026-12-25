# Staging deployment

Staging uses a separate t3.small Ubuntu 24.04 x86_64 EC2 host running the same
Docker Compose services as production. Vercel serves
`https://staging.suresight.app`; Caddy exposes the API at
`https://api.staging.suresight.app`. Neon, email credentials, media storage,
and application records must be staging-only. Never use a Neon branch copied
from production because it contains a copy of production data.

Pushes to `main` publish one immutable GHCR image tagged
`sha-<40-character-commit>`. After the image workflow succeeds, the staging
workflow deploys that exact image, runs database bootstrap and migrations,
checks API health and readiness, deploys the web app, invokes the reusable MCP
Inspector, and requests a sign-in code for the controlled staging inbox. A
designated operator completes sign-in from the inbox and approves the
`staging-email-verification` GitHub environment. Only then can the protected
production workflow promote that same commit.

## AWS prerequisites and first provisioning

The staging CloudFormation template creates a t3.small EC2 instance, encrypted
30 GiB gp3 disk, Elastic IP, public API security group, private staging media
bucket, short-retention release bucket, SSM instance role, and narrowly scoped
GitHub deployment roles, and a 2 GiB swap file. The GitHub OIDC provider is
created by the template;
the account inspection found no existing provider.

CloudFormation `CREATE_COMPLETE` means the instance resource launched; it does
not mean UserData finished installing Docker, Compose, Infisical, and the SSM
agent. Before the first deploy, wait for the instance to appear Online in SSM
and verify `sudo cloud-init status --wait` completes successfully. Check
`docker --version`, `docker compose version`, `infisical --version`, and
`snap.amazon-ssm-agent.amazon-ssm-agent.service` before relying on the host.

Use the existing staging VPC and public subnet only after confirming the
subnet routes to an Internet Gateway. Set `InspectorRunnerSecurityGroupId` to
the security group of the existing self-hosted runner that carries the
`staging-private` GitHub Actions label. That runner must be in the same VPC or
have private routing to it. The current AWS inspection did not find that
security group, so private MCP inspection cannot be provisioned until the
runner's network location and security group are identified. The stack allows
TCP 8081 only from that group; TCP 80 and 443 are the only world-facing ports.
There is no SSH ingress. Use SSM Session Manager.

Choose the Canonical Ubuntu 24.04 amd64 AMI for `us-east-1` and the exact
Bedrock model ARN the staging agent is allowed to invoke. Supply the existing
production instance ID and instance-role ARN so the release bucket can grant
that role read access for approved promotions. Review the template and its
change set before creating the stack. Do not reuse or alter the production
instance for staging.

The approximate always-on compute cost at the current us-east-1 Linux rate is
$15.26/month for t3.small. The Elastic IP adds about $3.65/month and 30 GiB
gp3 adds about $2.40/month, for a baseline near **$21.31/month**. Data
transfer, snapshots, CloudWatch, Bedrock, Neon, email, and applicable taxes are
extra. Standard T3 CPU credits avoid surplus-credit charges; watch CPU credit
balance and memory pressure. Step up to t3.medium (4 GiB) if a service
repeatedly hits its cap, the host swaps during normal traffic, or CPU credits
remain depleted while latency rises. [AWS T3 pricing and specifications](https://aws.amazon.com/ec2/instance-types/t3/),
[public IPv4 pricing](https://aws.amazon.com/vpc/pricing/),
[EBS pricing](https://aws.amazon.com/ebs/pricing/).

## External configuration

### DNS and Vercel

Set the `staging.suresight.app` custom domain on the existing SureSight Vercel
project. Set its project root directory to `apps/web`, and confirm production
deployments honor `apps/web/vercel.json`'s ignore command. Configure the GitHub
Actions Vercel token, organization ID, and project ID. GitHub Actions builds
the web project with
`NEXT_PUBLIC_SURESIGHT_API_URL=https://api.staging.suresight.app`, assigns the
staging hostname, and checks the resulting page. The protected promotion
workflow builds with `https://api.suresight.app` and deploys to production.
At Name.com, add the `staging` CNAME using the project-specific target shown in
Vercel Settings > Domains; keep the target Vercel gives you rather than using a
guessed global CNAME value. Vercel's current docs specify project-specific
CNAME targets for subdomains. [Vercel custom-domain setup](https://vercel.com/docs/domains/set-up-custom-domain).

After the stack exists, J'Lynn adds the Name.com A record
`api.staging.suresight.app` with the CloudFormation Elastic IP output. Keep
production DNS records unchanged. Wait for the staging DNS record to resolve
before expecting Caddy's automatic HTTPS certificate to issue.

### Neon

Create a separate empty Neon project for staging and a database named
`suresight`. Create the same scoped roles as production, including
`suresight_migrator`, `suresight_rw`, `suresight_ro`,
`suresight_account_purge`, `langgraph_rw`, and `langgraph_ro`. Grant database
`CREATE` to the two migration/bootstrap roles as documented by the Neon
bootstrap runbook. Use staging connection URLs for every application role.
Set `options=-csearch_path%3Dapp` on app-schema runtime URLs and
`options=-csearch_path%3Dlanggraph` on LangGraph URLs. Do not copy production
rows or production credentials.

### Infisical and application values

Create a staging project/environment and folder `/suresight/backend`. Create
an AWS-auth machine identity that permits only the staging EC2 instance role
ARN from the stack output and grants read access only to this folder and
environment. The instance uses that role directly; do not create a static
Infisical token. Store the following required Compose values in the folder,
using the names as written:

- `AWS_REGION`, `SURESIGHT_APP_ALEMBIC_HEAD`,
  `SURESIGHT_MEDIA_S3_BUCKET`, `SURESIGHT_API_APP_ORIGIN`.
- `DATABASE_URL_DIRECT`, `SURESIGHT_API_DATABASE_URL`,
  `SURESIGHT_API_ACCOUNT_PURGE_DATABASE_URL`,
  `SURESIGHT_API_LANGGRAPH_DATABASE_URL`, `SURESIGHT_MCP_DATABASE_URL`,
  `SURESIGHT_MCP_WRITE_DATABASE_URL`, `SURESIGHT_AGENT_DATABASE_URL`,
  `SURESIGHT_AGENT_DATABASE_URL_DIRECT`, `SURESIGHT_WORKER_DATABASE_URL`.
- `SURESIGHT_AGENT_INTERNAL_TOKEN`, `SURESIGHT_MCP_SESSION_SIGNING_KEY`,
  `SURESIGHT_LIVE_VIEW_SIGNING_KEY`, `SURESIGHT_API_WEB_SESSION_SIGNING_KEY`,
  `SURESIGHT_WORKER_ADMIN_OPERATOR_TOKEN`.
- `SURESIGHT_RING_APPSTORE_HMAC_KEY`, `SURESIGHT_RING_WEBHOOK_SIGNING_KEY`,
  `SURESIGHT_RING_OAUTH_CLIENT_ID`, `SURESIGHT_RING_OAUTH_CLIENT_SECRET`,
  `SURESIGHT_RING_APP_NAME`, `SURESIGHT_RING_APP_VERSION`,
  `SURESIGHT_RING_HARDWARE_ID`, `SURESIGHT_RING_TOKEN_ENCRYPTION_KEYS`,
  `SURESIGHT_RING_CURRENT_KEY_VERSION`,
  `SURESIGHT_RING_STATIC_EGRESS_PROXY_URL` (empty if unused).
- `SURESIGHT_EMAIL_PROVIDER` (`resend`), `SURESIGHT_RESEND_API_KEY`,
  `SURESIGHT_RESEND_FROM`, `SURESIGHT_RESEND_WEBHOOK_SECRET`,
  `SURESIGHT_VAPID_PUBLIC_KEY`, `SURESIGHT_VAPID_PRIVATE_KEY_PEM`,
  `SURESIGHT_VAPID_SUBJECT`.
- `SURESIGHT_VISION_BEDROCK_ENABLED`, `SURESIGHT_VISION_LIVE_TRANSPORT_VERIFIED`,
  `SURESIGHT_VISION_STREAM_PROTOCOL` (normally `whep`),
  `SURESIGHT_AGENT_BEDROCK_MODEL_ID`, `SURESIGHT_TEXT_ENABLED`,
  `SURESIGHT_WEATHER_USER_AGENT`, `SURESIGHT_OTLP_ENDPOINT`,
  `SURESIGHT_OTLP_HEADERS`.
- Optional `SURESIGHT_VISION_BEDROCK_MODEL_ID`,
  `SURESIGHT_AGENT_BEDROCK_FALLBACK_MODEL_ID`,
  `SURESIGHT_ALEXA_SMART_HOME_SKILL_ID`,
  `SURESIGHT_ALEXA_SMART_HOME_BRIDGE_SECRET`, `SURESIGHT_ALEXA_LWA_CLIENT_ID`,
  `SURESIGHT_ALEXA_LWA_CLIENT_SECRET`, `SURESIGHT_ALEXA_TOKEN_KEYS`, and
  `SURESIGHT_ALEXA_EVENT_GATEWAY_URL`. Set Alexa values only when staging
  Alexa credentials and endpoints exist.
- `SURESIGHT_GHCR_USERNAME` and `SURESIGHT_GHCR_READ_TOKEN`, scoped to read
  the private backend package.

`SURESIGHT_RING_DEVELOPER_ACCESS_TOKEN` is a local development-only value from
`.env.example`; do not configure it in staging or production.

The staging workflow passes the image SHA as a local environment value to
Infisical; do not store `SURESIGHT_IMAGE_TAG` in the Infisical folder. All other
application configuration comes from the staging folder. The host
uses Ubuntu's AWS CLI v1 for `aws s3 cp` and production Parameter Store reads
(`ssm get-parameter` and `ssm get-parameters-by-path`). AWS CLI v1 documents
the options used by these calls in its [`s3 cp`](https://docs.aws.amazon.com/cli/v1/reference/s3/cp.html),
[`ssm get-parameter`](https://docs.aws.amazon.com/cli/v1/reference/ssm/get-parameter.html),
and [`ssm get-parameters-by-path`](https://docs.aws.amazon.com/cli/v1/reference/ssm/get-parameters-by-path.html)
references. The GitHub runner uses the shared deploy helper for SSM commands
and polls command status with a finite deadline instead of the 100-second
default waiter. The
instance installs the standalone Infisical CLI 0.46.4 amd64 Debian release
asset after verifying its pinned SHA256, so it does not depend on Ubuntu's
packaged Node version or a moving apt repository. The pinned Vercel CLI runs in
the workflow's Node 22.23.4 environment.
The staging deploy workflow serializes the entire run, including manual inbox
approval. GitHub Actions keeps one running and one pending run per concurrency
group; a newer main commit can replace the pending run. Only the latest pending
commit is guaranteed a staging verification. Complete the running approval
promptly and confirm the desired commit has a successful staging run before
promoting it.
Keep production Ring, Alexa, database, Resend, and signing credentials out of
this environment. The Ring staging endpoints/credentials must be registered
separately before Ring linking can be tested here.

### GitHub environments and variables

Configure repository variables and secrets without putting values in Git:

| Scope | Name | Value |
| --- | --- | --- |
| Repository variables | `AWS_REGION` | `us-east-1` |
| Repository variables | `SURESIGHT_STAGING_INSTANCE_ID` | CloudFormation instance output |
| Repository variables | `SURESIGHT_STAGING_RELEASE_BUCKET` | CloudFormation bucket output |
| Repository variables | `SURESIGHT_INFISICAL_PROJECT_ID` | Staging Infisical project ID |
| Repository variables | `SURESIGHT_INFISICAL_MACHINE_IDENTITY_ID` | Staging AWS-auth machine identity ID |
| Repository variables | `VERCEL_ORG_ID` | Vercel team or organization ID |
| Repository variables | `VERCEL_PROJECT_ID` | Vercel project ID for the Next.js app |
| Repository variables | `SURESIGHT_STAGING_MCP_URL` | Private URL from stack output, `http://<private-ip>:8081/mcp/` |
| Repository variables | `SURESIGHT_EVAL_AWS_REGION` and eval settings | Current Inspector evaluation settings |
| Repository secret | `AWS_STAGING_DEPLOY_ROLE_ARN` | CloudFormation staging deploy role output |
| Repository secret | `VERCEL_TOKEN` | Vercel token authorized for this project |
| Repository secret | `SURESIGHT_STAGING_PROFILE_TOKENS` | Staging-only MCP role profile tokens |
| Repository secret | `SURESIGHT_STAGING_TEST_EMAIL` | Controlled staging inbox address |
| Repository secret | `LANGSMITH_API_KEY` | Required only by scheduled Inspector evaluations |
| `production` environment secret | `AWS_PRODUCTION_PROMOTION_ROLE_ARN` | CloudFormation production promotion role output |
| `production` environment variables | `AWS_REGION`, `SURESIGHT_PRODUCTION_INSTANCE_ID`, `SURESIGHT_STAGING_RELEASE_BUCKET` | AWS region and existing production outputs |
| `production` environment protection | Required reviewers | At least one authorized release approver |
| `staging-email-verification` environment protection | Required reviewers | The operator who checks the controlled inbox and signs in |

The Inspector runner needs the `staging-private` label, network access to the
stack's private IP on port 8081, and access to the protected staging profile
tokens. Keep those tokens scoped to the staging MCP installation.
The Vercel project must use `apps/web` as its Root Directory. The workflows run
Vercel CLI commands from the repository root without changing the CLI working
directory; Vercel applies the configured project Root Directory.

`AgentBedrockModelArn` must be a regional `foundation-model` ARN for the
current `StagingInstanceRole` policy. The selected ARN is supplied during stack
provisioning and is not present in this repository. If it is a cross-region
inference profile instead, add permission for the profile ARN and each
destination foundation-model ARN before provisioning; the current policy is
not sufficient for cross-region inference.

## Deploy, promote, and recover

1. Merge to `main`; the backend image workflow publishes the full-SHA image.
2. The staging workflow waits for that workflow to succeed, deploys its SHA,
   runs bootstrap/migrations, and checks API `/healthz` and `/readyz`.
3. It deploys the Vercel staging app, runs MCP Inspector, and requests a code
   for the controlled staging inbox. Open the `Manual live email and session
   verification` job, inspect the code in that inbox, sign in at
   `https://staging.suresight.app/login`, and approve the protected
   `staging-email-verification` job only after the authenticated session works.
4. Dispatch **Promote verified release to production** from `main`, entering
   the exact full commit SHA shown by the successful staging workflow. The
   backend deployment must pass health checks before the production image tag
   is updated in Parameter Store. The promotion passes that approved tag
   directly to the SSM loader, so the first deploy does not require a preseeded
   tag. The generated host `.env` also receives the approved tag before Compose
   starts, keeping manual Compose restarts aligned with the running release.
   The `production` environment reviewer approval is the final release gate.
5. Check both production health endpoints and the web app after promotion.

To roll back application code, dispatch the promotion workflow for a prior
commit whose staging workflow passed. The database is not automatically
downgraded. Review migration compatibility and restore a compatible backup
only under the database recovery plan.

Use SSM Session Manager for host inspection. Check service state with
`sudo docker ps --filter label=com.docker.compose.project=suresight-staging`;
follow a service with `sudo docker logs --tail=200 -f
suresight-staging-api-1` (substitute `worker`, `agent`, `mcp`, or `caddy` as
needed). Inspect CloudWatch CPU credit metrics, `docker stats`, free memory,
swap, container restarts, and OOM events. Do not print the Infisical values or
include them in operator notes.

## Deployment approval boundary

The repository change prepares configuration and workflows only. Creating the
CloudFormation stack allocates billable resources and requires a separately
reviewed stack change set after the VPC, Inspector runner security group,
Ubuntu AMI, Bedrock model ARN, and production role inputs are confirmed. The
first staging deployment also requires the external Neon, Infisical, Vercel,
DNS, email, and GitHub environment setup above.
