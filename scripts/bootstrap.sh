#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.lock
.venv/bin/pip install --no-deps -e .
if [[ -f .env ]]; then set -a; source .env; set +a; fi
.venv/bin/python scripts/migrate.py
