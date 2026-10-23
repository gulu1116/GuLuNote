#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
source scripts/common.sh "$@"
if [[ $MODE == compose ]]; then exec docker compose --env-file .env -f deploy/compose.yaml ps; fi
exec "$GULUNOTE_PYTHON" scripts/doctor.py
