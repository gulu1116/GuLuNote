#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
source scripts/common.sh "$@"
if [[ $MODE == compose ]]; then exec python3 deploy/run.py ps; fi
exec "$GULUNOTE_PYTHON" scripts/doctor.py
