#!/usr/bin/env bash
set -euo pipefail

readonly release_root=/opt/suresight-staging/releases
readonly compose_base=docker-compose.prod.yml
readonly compose_stage=docker-compose.staging.yml

if [[ "${EUID}" -ne 0 ]]; then
    printf '%s\n' 'This deployment must run as root through AWS Systems Manager.' >&2
    exit 1
fi

if [[ "${1:-}" == "--runtime" ]]; then
    release_dir=${2:?A staging release directory is required}
    cd "${release_dir}"

    for required_name in \
        SURESIGHT_IMAGE_TAG SURESIGHT_GHCR_USERNAME SURESIGHT_GHCR_READ_TOKEN \
        SURESIGHT_API_APP_ORIGIN SURESIGHT_API_DATABASE_URL DATABASE_URL_DIRECT \
        SURESIGHT_AGENT_DATABASE_URL_DIRECT SURESIGHT_APP_ALEMBIC_HEAD; do
        if [[ -z "${!required_name:-}" ]]; then
            printf 'Required staging setting is missing: %s\n' "${required_name}" >&2
            exit 1
        fi
    done

    if [[ ! "${SURESIGHT_IMAGE_TAG}" =~ ^sha-[0-9a-f]{40}$ ]]; then
        printf '%s\n' 'SURESIGHT_IMAGE_TAG must be an immutable full commit SHA tag.' >&2
        exit 1
    fi

    readonly compose=(docker compose --project-name suresight-staging \
        --file "${release_dir}/${compose_base}" \
        --file "${release_dir}/${compose_stage}")
    auth_dir=$(mktemp -d /run/suresight-staging-docker-auth.XXXXXX)
    readonly auth_dir
    chmod 0700 "${auth_dir}"
    export DOCKER_CONFIG="${auth_dir}"
    trap 'rm -rf "${auth_dir}"' EXIT

    "${compose[@]}" config --quiet
    printf '%s' "${SURESIGHT_GHCR_READ_TOKEN}" | docker login ghcr.io \
        --username "${SURESIGHT_GHCR_USERNAME}" --password-stdin >/dev/null
    unset INFISICAL_TOKEN SURESIGHT_GHCR_READ_TOKEN
    "${compose[@]}" pull
    "${compose[@]}" --profile ops run --rm --pull never db-bootstrap
    "${compose[@]}" --profile ops run --rm --pull never migrate
    "${compose[@]}" up --detach --remove-orphans --no-build --pull never

    curl --fail --silent --show-error --max-time 15 --retry 12 --retry-delay 5 --retry-all-errors --retry-connrefused \
        https://api.staging.suresight.app/healthz >/dev/null
    curl --fail --silent --show-error --max-time 15 --retry 12 --retry-delay 5 --retry-all-errors --retry-connrefused \
        https://api.staging.suresight.app/readyz >/dev/null
    "${compose[@]}" ps
    exit 0
fi

image_tag=${1:?A full backend commit SHA is required}
if [[ ! "${image_tag}" =~ ^sha-[0-9a-f]{40}$ ]]; then
    printf '%s\n' 'The staging release tag must be sha- followed by 40 lowercase hexadecimal characters.' >&2
    exit 1
fi

if [[ -z "${INFISICAL_MACHINE_IDENTITY_ID:-}" || -z "${INFISICAL_PROJECT_ID:-}" ]]; then
    printf '%s\n' 'INFISICAL_MACHINE_IDENTITY_ID and INFISICAL_PROJECT_ID must be configured for the staging host.' >&2
    exit 1
fi

release_dir="${release_root}/${image_tag}"
if [[ ! -f "${release_dir}/${compose_base}" || ! -f "${release_dir}/${compose_stage}" ]]; then
    printf 'The staging release bundle is incomplete: %s\n' "${image_tag}" >&2
    exit 1
fi

identity_token=$(infisical login --method=aws-iam \
    --machine-identity-id "${INFISICAL_MACHINE_IDENTITY_ID}" --silent --plain)
if [[ -z "${identity_token}" ]]; then
    printf '%s\n' 'Infisical AWS authentication returned no access token.' >&2
    exit 1
fi

export SURESIGHT_IMAGE_TAG="${image_tag}"
INFISICAL_TOKEN="${identity_token}" infisical run --projectId "${INFISICAL_PROJECT_ID}" --env staging \
    --path /suresight/backend --prefer-local-env --silent -- \
    bash "${release_dir}/scripts/deploy_staging_runtime.sh" --runtime "${release_dir}"
unset identity_token
