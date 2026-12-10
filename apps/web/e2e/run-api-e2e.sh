#!/usr/bin/env bash
set -euo pipefail

repo_root="$(git -C "$(dirname "$0")/../../.." rev-parse --show-toplevel)"
compose=(docker compose -p suresight-web-e2e -f "$repo_root/docker-compose.web-e2e.yml")

cleanup() {
  status=$?
  cleanup_status=0
  if (( status != 0 )); then
    "${compose[@]}" logs api || cleanup_status=$?
  fi
  "${compose[@]}" down --remove-orphans || cleanup_status=$?
  if (( status != 0 )); then
    return "$status"
  fi
  return "$cleanup_status"
}
trap cleanup EXIT

"${compose[@]}" up -d --wait postgres
"${compose[@]}" run --rm migration
"${compose[@]}" up -d --wait api

cd "$repo_root/apps/web"
PLAYWRIGHT_HOST_PLATFORM_OVERRIDE=ubuntu24.04-x64 \
SURESIGHT_WEB_E2E_API_ORIGIN=http://localhost:8001 \
npx playwright test --config playwright.api.config.ts
