#!/usr/bin/env bash
set -euo pipefail

case "${VERCEL_ENV:-}" in
    production)
        printf '%s\n' 'Production Git deployments are disabled; use the approved staging promotion workflow.'
        exit 0
        ;;
    preview|development)
        exit 1
        ;;
    *)
        printf '%s\n' 'Unknown Vercel environment; skipping Git deployment to preserve the production promotion gate.'
        exit 0
        ;;
esac
