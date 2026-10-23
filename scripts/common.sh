#!/usr/bin/env bash
# Sourced by entry points after changing to repository root.
set -euo pipefail
MODE=native
if [[ $# -gt 0 ]]; then
  [[ $# == 2 && $1 == --mode && ($2 == native || $2 == compose) ]] || { echo 'usage: --mode native|compose' >&2; exit 2; }
  MODE=$2
fi
if [[ -f .env ]]; then set -a; source .env; set +a; fi
export PYTHONPATH="$PWD/backend${PYTHONPATH:+:$PYTHONPATH}"
GULUNOTE_PYTHON=${GULUNOTE_PYTHON:-.venv/bin/python}
