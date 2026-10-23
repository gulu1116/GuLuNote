#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ -f .env ]]; then set -a; source .env; set +a; fi
if [[ "${2:-native}" == compose ]]; then exec docker compose -f deploy/compose.yaml stop; fi
kill -TERM "$(cat "${GULUNOTE_DATA_ROOT:-data}/runtime/supervisor.pid")"
