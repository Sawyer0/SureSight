#!/usr/bin/env bash
set -euo pipefail

readonly release_root=/opt/suresight-production/releases
readonly compose_file=docker-compose.prod.yml

if [[ "${EUID}" -ne 0 ]]; then
    printf '%s\n' 'This deployment must run as root through AWS Systems Manager.' >&2
    exit 1
fi

image_tag=${1:?A staging-verified backend commit SHA is required}
if [[ ! "${image_tag}" =~ ^sha-[0-9a-f]{40}$ ]]; then
    printf '%s\n' 'The production release tag must be sha- followed by 40 lowercase hexadecimal characters.' >&2
    exit 1
fi
if [[ -z "${AWS_REGION:-}" ]]; then
    AWS_REGION=$(aws configure get region || true)
fi
: "${AWS_REGION:?AWS_REGION must be exported or configured in the AWS CLI}"
export AWS_REGION

release_dir="${release_root}/${image_tag}"
if [[ ! -f "${release_dir}/${compose_file}" || ! -f "${release_dir}/scripts/load_prod_env_from_ssm.py" ]]; then
    printf 'The production release bundle is incomplete: %s\n' "${image_tag}" >&2
    exit 1
fi

install -d -o root -g root -m 0750 /etc/suresight
python3 "${release_dir}/scripts/load_prod_env_from_ssm.py" \
    --path /suresight/production --region "${AWS_REGION}" \
    --output /etc/suresight/.env \
    --image-tag-output /etc/suresight/image-tag.env \
    --image-tag "${image_tag}"
chown root:root /etc/suresight/.env /etc/suresight/image-tag.env
chmod 0600 /etc/suresight/.env /etc/suresight/image-tag.env

readonly compose=(docker compose --project-name suresight \
    --env-file /etc/suresight/.env \
    --env-file /etc/suresight/image-tag.env \
    --file "${release_dir}/${compose_file}")
auth_dir=$(mktemp -d /run/suresight-production-docker-auth.XXXXXX)
readonly auth_dir
chmod 0700 "${auth_dir}"
export DOCKER_CONFIG="${auth_dir}"
trap 'rm -rf "${auth_dir}"' EXIT

registry_user=$(aws ssm get-parameter --name /suresight/registry/GHCR_USERNAME \
    --region "${AWS_REGION}" --query Parameter.Value --output text)
registry_token=$(aws ssm get-parameter --name /suresight/registry/GHCR_READ_TOKEN \
    --with-decryption --region "${AWS_REGION}" --query Parameter.Value --output text)
printf '%s' "${registry_token}" | docker login ghcr.io \
    --username "${registry_user}" --password-stdin >/dev/null
unset registry_token

"${compose[@]}" config --quiet
"${compose[@]}" pull
"${compose[@]}" --profile ops run --rm --pull never db-bootstrap
"${compose[@]}" --profile ops run --rm --pull never migrate
"${compose[@]}" up --detach --remove-orphans --no-build --pull never

curl --fail --silent --show-error --max-time 15 --retry 12 --retry-delay 5 --retry-all-errors --retry-connrefused \
    https://api.suresight.app/healthz >/dev/null
curl --fail --silent --show-error --max-time 15 --retry 12 --retry-delay 5 --retry-all-errors --retry-connrefused \
    https://api.suresight.app/readyz >/dev/null
"${compose[@]}" ps
