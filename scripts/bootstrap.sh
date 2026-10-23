#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
source scripts/common.sh "$@"
if [[ ! -f front/src/data/server.ts ]]; then
  echo '缺少真实服务前端适配；请先按README应用 frontend-patches/integration.patch。' >&2
  exit 1
fi
if [[ $MODE == compose ]]; then
  docker compose --env-file .env -f deploy/compose.yaml build
  exit
fi
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.lock
.venv/bin/pip install --no-deps -e .
if [[ -f front/package-lock.json ]]; then (cd front && npm ci && npm run build); else
  echo '缺少已应用补丁的front目录；API可用，完整界面需要按README补入原前端。' >&2
fi
.venv/bin/python -m playwright install chromium
.venv/bin/python scripts/migrate.py
